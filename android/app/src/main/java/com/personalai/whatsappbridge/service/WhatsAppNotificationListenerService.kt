package com.personalai.whatsappbridge.service

import android.content.ComponentName
import android.content.Intent
import android.os.Build
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import android.util.Log
import com.personalai.whatsappbridge.config.BridgeConfig
import com.personalai.whatsappbridge.diagnostics.BridgeDiagnosticsStore
import com.personalai.whatsappbridge.model.DeviceCredentials
import com.personalai.whatsappbridge.parser.WhatsAppNotificationParser
import com.personalai.whatsappbridge.reply.RemoteInputReplyExecutor
import com.personalai.whatsappbridge.security.DeviceCredentialStore
import com.personalai.whatsappbridge.worker.EventDeliveryWorker
import java.util.concurrent.Executors

/**
 * Listens for WhatsApp notifications when explicitly authorized by the user.
 * Never logs message contents and never accesses WhatsApp's private storage.
 */
class WhatsAppNotificationListenerService : NotificationListenerService() {

    @Volatile
    private var isConnected: Boolean = false

    override fun onListenerConnected() {
        super.onListenerConnected()
        isConnected = true
        listenerConnectedState = true
        BridgeDiagnosticsStore(applicationContext).updateListenerState(connected = true)
        Log.i(TAG, "NotificationListener connected")
        sendBroadcast(Intent(BridgeConfig.ACTION_LISTENER_STATE_CHANGED).setPackage(packageName))
        val appCtx = applicationContext
        deliveryExecutor.execute {
            syncActiveNotifications(appCtx)
            EventDeliveryWorker.drainPendingIfPaired(appCtx)
        }
    }

    override fun onListenerDisconnected() {
        isConnected = false
        listenerConnectedState = false
        BridgeDiagnosticsStore(applicationContext).updateListenerState(connected = false)
        Log.i(TAG, "NotificationListener disconnected")
        sendBroadcast(Intent(BridgeConfig.ACTION_LISTENER_STATE_CHANGED).setPackage(packageName))
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
            try {
                requestRebind(ComponentName(this, WhatsAppNotificationListenerService::class.java))
            } catch (_: Throwable) {
                // Ignore if OS revokes permission
            }
        }
        super.onListenerDisconnected()
    }

    override fun onNotificationPosted(sbn: StatusBarNotification?) {
        if (sbn == null) return
        if (!WhatsAppNotificationParser.isEligiblePackage(sbn.packageName)) return

        val store = DeviceCredentialStore(applicationContext)
        if (store.isPaused()) {
            return
        }
        val creds = store.loadCredentials() ?: return

        val snapshot = WhatsAppNotificationParser.extractSnapshot(sbn)
        val event = WhatsAppNotificationParser.parseSnapshot(snapshot, creds.deviceId) ?: return

        // Suppress only immediate RemoteInput re-posts (3s) or exact reply echoes (60s)
        if (RemoteInputReplyExecutor.shouldSuppressEcho(event.conversationIdentifier, event.messageText)) {
            return
        }

        // Cache active RemoteInput target correlated with both eventId and conversationIdentifier
        val actionState = RemoteInputReplyExecutor.cacheFromNotification(
            sbn = sbn,
            conversationIdentifier = event.conversationIdentifier,
            eventId = event.eventId
        )
        BridgeDiagnosticsStore(applicationContext).recordNotificationSeen(actionState = actionState)

        // Do not forward redacted or empty notifications to the AI backend
        if (event.isRedacted || event.messageText.isNullOrBlank()) {
            return
        }

        // Deliver immediately off the main thread; fall back to WorkManager on exception or transient error
        val appCtx = applicationContext
        val payloadStr = event.toJson().toString()
        deliveryExecutor.execute {
            deliverEventPayloadOrEnqueue(appCtx, creds, event.eventId, payloadStr)
        }
    }

    private fun syncActiveNotifications(appCtx: android.content.Context) {
        val store = DeviceCredentialStore(appCtx)
        if (store.isPaused()) return
        val creds = store.loadCredentials() ?: return
        val diag = BridgeDiagnosticsStore(appCtx)
        val active = try {
            activeNotifications
        } catch (_: Throwable) {
            null
        } ?: return

        for (sbn in active) {
            if (sbn == null || !WhatsAppNotificationParser.isEligiblePackage(sbn.packageName)) continue
            val snapshot = WhatsAppNotificationParser.extractSnapshot(sbn)
            val event = WhatsAppNotificationParser.parseSnapshot(snapshot, creds.deviceId) ?: continue

            RemoteInputReplyExecutor.cacheFromNotification(
                sbn = sbn,
                conversationIdentifier = event.conversationIdentifier,
                eventId = event.eventId
            )

            if (event.isRedacted || event.messageText.isNullOrBlank()) continue
            if (RemoteInputReplyExecutor.shouldSuppressEcho(event.conversationIdentifier, event.messageText)) continue
            if (diag.wasEventSubmitted(event.eventId)) continue

            val payloadStr = event.toJson().toString()
            deliverEventPayloadOrEnqueue(appCtx, creds, event.eventId, payloadStr)
        }
    }

    private fun deliverEventPayloadOrEnqueue(
        appCtx: android.content.Context,
        creds: DeviceCredentials,
        eventId: String,
        payloadStr: String
    ) {
        try {
            val outcome = EventDeliveryWorker.deliverNow(appCtx, creds, payloadStr)
            if (outcome == com.personalai.whatsappbridge.worker.DeliveryOutcome.RETRY) {
                EventDeliveryWorker.enqueue(
                    context = appCtx,
                    eventId = eventId,
                    eventJson = payloadStr
                )
            }
        } catch (_: Throwable) {
            EventDeliveryWorker.enqueue(
                context = appCtx,
                eventId = eventId,
                eventJson = payloadStr
            )
        }
    }

    override fun onNotificationRemoved(sbn: StatusBarNotification?) {
        if (sbn == null) return
        if (WhatsAppNotificationParser.isEligiblePackage(sbn.packageName)) {
            RemoteInputReplyExecutor.removeByNotificationKey(sbn.key, sbn.postTime)
        }
    }

    companion object {
        private const val TAG = "WhatsAppBridgeListener"
        private val deliveryExecutor = Executors.newCachedThreadPool()

        @Volatile
        var listenerConnectedState: Boolean = false
            private set
    }
}
