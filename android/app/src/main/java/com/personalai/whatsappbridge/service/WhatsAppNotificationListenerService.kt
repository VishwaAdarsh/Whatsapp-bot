package com.personalai.whatsappbridge.service

import android.content.ComponentName
import android.content.Intent
import android.os.Build
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import android.util.Log
import com.personalai.whatsappbridge.config.BridgeConfig
import com.personalai.whatsappbridge.diagnostics.BridgeDiagnosticsStore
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

        // Cache active RemoteInput target if available & record honest action state
        val actionState = RemoteInputReplyExecutor.cacheFromNotification(sbn, event.conversationIdentifier)
        BridgeDiagnosticsStore(applicationContext).recordNotificationSeen(actionState = actionState)

        // Do not forward redacted or empty notifications to the AI backend
        if (event.isRedacted || event.messageText.isNullOrBlank()) {
            return
        }

        // Deliver immediately off the main thread; fall back to WorkManager on exception or transient error
        val appCtx = applicationContext
        val payloadStr = event.toJson().toString()
        deliveryExecutor.execute {
            try {
                val outcome = EventDeliveryWorker.deliverNow(appCtx, creds, payloadStr)
                if (outcome == com.personalai.whatsappbridge.worker.DeliveryOutcome.RETRY) {
                    EventDeliveryWorker.enqueue(
                        context = appCtx,
                        eventId = event.eventId,
                        eventJson = payloadStr
                    )
                }
            } catch (_: Throwable) {
                EventDeliveryWorker.enqueue(
                    context = appCtx,
                    eventId = event.eventId,
                    eventJson = payloadStr
                )
            }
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
