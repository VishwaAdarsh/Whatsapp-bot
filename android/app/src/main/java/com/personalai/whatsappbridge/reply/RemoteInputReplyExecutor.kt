package com.personalai.whatsappbridge.reply

import android.app.Notification
import android.app.PendingIntent
import android.app.RemoteInput
import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.service.notification.StatusBarNotification
import com.personalai.whatsappbridge.config.BridgeConfig
import java.util.concurrent.ConcurrentHashMap

data class CachedReplyTarget(
    val notificationKey: String,
    val conversationIdentifier: String,
    val actionIntent: PendingIntent,
    val remoteInputs: Array<RemoteInput>,
    val cachedAtMs: Long
)

data class ReplyDispatchResult(
    val status: String, // "accepted" | "failed" | "expired"
    val failureReason: String? = null
)

/**
 * Caches active WhatsApp RemoteInput reply actions and executes them safely.
 * Never invents delivery guarantees: reports whether PendingIntent.send() was accepted or failed.
 */
data class LastSentReply(
    val replyText: String,
    val sentAtMs: Long
)

object RemoteInputReplyExecutor {
    private val cache = ConcurrentHashMap<String, CachedReplyTarget>()
    private val recentReplies = ConcurrentHashMap<String, LastSentReply>()

    fun shouldSuppressEcho(
        conversationIdentifier: String?,
        messageText: String?,
        burstWindowMs: Long = 3_000L,
        echoWindowMs: Long = 60_000L
    ): Boolean {
        if (conversationIdentifier.isNullOrBlank()) return false
        val last = recentReplies[conversationIdentifier] ?: return false
        val elapsed = System.currentTimeMillis() - last.sentAtMs
        if (elapsed < burstWindowMs) return true
        val incoming = messageText?.trim().orEmpty()
        return elapsed < echoWindowMs && incoming.isNotEmpty() && incoming == last.replyText.trim()
    }

    fun cacheFromNotification(sbn: StatusBarNotification, conversationIdentifier: String?) {
        if (conversationIdentifier.isNullOrBlank()) return
        val actions = sbn.notification.actions ?: return
        val replyAction = actions.firstOrNull { action ->
            val inputs = action.remoteInputs
            inputs != null && inputs.any { it.allowFreeFormInput } && action.actionIntent != null
        } ?: return

        val remoteInputs = replyAction.remoteInputs ?: return
        val pendingIntent = replyAction.actionIntent ?: return

        cache[conversationIdentifier] = CachedReplyTarget(
            notificationKey = sbn.key,
            conversationIdentifier = conversationIdentifier,
            actionIntent = pendingIntent,
            remoteInputs = remoteInputs,
            cachedAtMs = System.currentTimeMillis()
        )
    }

    fun removeByNotificationKey(notificationKey: String) {
        cache.entries.removeIf { it.value.notificationKey == notificationKey }
    }

    fun hasActiveReplyTarget(conversationIdentifier: String): Boolean {
        val target = cache[conversationIdentifier] ?: return false
        if (System.currentTimeMillis() - target.cachedAtMs > BridgeConfig.REPLY_CACHE_TTL_MS) {
            cache.remove(conversationIdentifier)
            return false
        }
        return true
    }

    fun executeReply(
        context: Context,
        conversationIdentifier: String,
        replyText: String
    ): ReplyDispatchResult {
        val target = cache[conversationIdentifier]
            ?: return ReplyDispatchResult("expired", "No active reply notification cached.")

        if (System.currentTimeMillis() - target.cachedAtMs > BridgeConfig.REPLY_CACHE_TTL_MS) {
            cache.remove(conversationIdentifier)
            return ReplyDispatchResult("expired", "Cached reply action exceeded TTL.")
        }

        val primaryInput = target.remoteInputs.firstOrNull { it.allowFreeFormInput }
            ?: return ReplyDispatchResult("failed", "No free-form RemoteInput available.")

        val fillInIntent = Intent()
        val resultsBundle = Bundle().apply {
            putCharSequence(primaryInput.resultKey, replyText)
        }
        RemoteInput.addResultsToIntent(target.remoteInputs, fillInIntent, resultsBundle)

        return try {
            target.actionIntent.send(context, 0, fillInIntent)
            cache.remove(conversationIdentifier)
            recentReplies[conversationIdentifier] = LastSentReply(
                replyText = replyText,
                sentAtMs = System.currentTimeMillis()
            )
            ReplyDispatchResult("accepted")
        } catch (_: PendingIntent.CanceledException) {
            cache.remove(conversationIdentifier)
            ReplyDispatchResult("expired", "WhatsApp reply PendingIntent was canceled or expired.")
        } catch (exc: Exception) {
            ReplyDispatchResult("failed", "Reply dispatch error: ${exc.javaClass.simpleName}")
        }
    }
}
