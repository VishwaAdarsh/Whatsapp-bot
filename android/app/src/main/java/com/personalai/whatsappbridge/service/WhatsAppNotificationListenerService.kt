package com.personalai.whatsappbridge.service

import android.content.Intent
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import android.util.Log
import com.personalai.whatsappbridge.config.BridgeConfig
import com.personalai.whatsappbridge.parser.WhatsAppNotificationParser
import com.personalai.whatsappbridge.reply.RemoteInputReplyExecutor
import com.personalai.whatsappbridge.security.DeviceCredentialStore
import com.personalai.whatsappbridge.worker.EventDeliveryWorker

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
        Log.i(TAG, "NotificationListener connected")
        sendBroadcast(Intent(BridgeConfig.ACTION_LISTENER_STATE_CHANGED).setPackage(packageName))
    }

    override fun onListenerDisconnected() {
        isConnected = false
        listenerConnectedState = false
        Log.i(TAG, "NotificationListener disconnected")
        sendBroadcast(Intent(BridgeConfig.ACTION_LISTENER_STATE_CHANGED).setPackage(packageName))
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

        // Cache active RemoteInput target if available
        RemoteInputReplyExecutor.cacheFromNotification(sbn, event.conversationIdentifier)

        // Do not forward redacted or empty notifications to the AI backend
        if (event.isRedacted || event.messageText.isNullOrBlank()) {
            return
        }

        // Enqueue for persistent, idempotent delivery (never log message text)
        EventDeliveryWorker.enqueue(
            context = applicationContext,
            eventId = event.eventId,
            eventJson = event.toJson().toString()
        )
    }

    override fun onNotificationRemoved(sbn: StatusBarNotification?) {
        if (sbn == null) return
        if (WhatsAppNotificationParser.isEligiblePackage(sbn.packageName)) {
            RemoteInputReplyExecutor.removeByNotificationKey(sbn.key)
        }
    }

    companion object {
        private const val TAG = "WhatsAppBridgeListener"

        @Volatile
        var listenerConnectedState: Boolean = false
            private set
    }
}
