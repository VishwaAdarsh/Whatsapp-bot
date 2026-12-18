package com.personalai.whatsappbridge.reply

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
    val cachedAtMs: Long,
    val postTimeMs: Long = cachedAtMs
)

data class ReplyDispatchResult(
    val status: String, // "accepted" | "failed" | "expired"
    val failureReason: String? = null,
    val actionState: String = "UNAVAILABLE" // "AVAILABLE" | "UNAVAILABLE" | "EXPIRED"
)

data class LastSentReply(
    val replyText: String,
    val sentAtMs: Long
)

/**
 * Pure JVM-testable cache state helpers (expiry, replacement, duplicate dispatch guards).
 */
object ReplyCacheLogic {
    fun isExpired(cachedAtMs: Long, nowMs: Long, ttlMs: Long = BridgeConfig.REPLY_CACHE_TTL_MS): Boolean {
        return (nowMs - cachedAtMs) > ttlMs
    }

    fun shouldEvictOnRemoval(
        cachedNotificationKey: String,
        cachedPostTimeMs: Long,
        removedNotificationKey: String,
        removedPostTimeMs: Long
    ): Boolean {
        return cachedNotificationKey == removedNotificationKey && cachedPostTimeMs <= removedPostTimeMs
    }

    fun shouldSuppressEcho(
        lastSent: LastSentReply?,
        messageText: String?,
        nowMs: Long,
        burstWindowMs: Long = 3_000L,
        echoWindowMs: Long = 60_000L
    ): Boolean {
        if (lastSent == null) return false
        val elapsed = nowMs - lastSent.sentAtMs
        if (elapsed < 0L) return false
        if (elapsed < burstWindowMs) return true
        val incoming = messageText?.trim().orEmpty()
        return elapsed < echoWindowMs && incoming.isNotEmpty() && incoming == lastSent.replyText.trim()
    }
}

/**
 * Caches active WhatsApp RemoteInput reply actions and executes them safely.
 * Never claims recipient delivery without dispatch evidence and prevents duplicate execution per replyId.
 */
object RemoteInputReplyExecutor {
    private val cache = ConcurrentHashMap<String, CachedReplyTarget>()
    private val recentReplies = ConcurrentHashMap<String, LastSentReply>()
    private val handledReplyOutcomes = ConcurrentHashMap<String, String>()

    fun shouldSuppressEcho(
        conversationIdentifier: String?,
        messageText: String?,
        burstWindowMs: Long = 3_000L,
        echoWindowMs: Long = 60_000L
    ): Boolean {
        if (conversationIdentifier.isNullOrBlank()) return false
        val last = recentReplies[conversationIdentifier]
        return ReplyCacheLogic.shouldSuppressEcho(
            lastSent = last,
            messageText = messageText,
            nowMs = System.currentTimeMillis(),
            burstWindowMs = burstWindowMs,
            echoWindowMs = echoWindowMs
        )
    }

    fun cacheFromNotification(sbn: StatusBarNotification, conversationIdentifier: String?): String {
        if (conversationIdentifier.isNullOrBlank()) return "UNAVAILABLE"
        val actions = sbn.notification.actions ?: return "UNAVAILABLE"
        val replyAction = actions.firstOrNull { action ->
            val inputs = action.remoteInputs
            inputs != null && inputs.any { it.allowFreeFormInput } && action.actionIntent != null
        } ?: return "UNAVAILABLE"

        val remoteInputs = replyAction.remoteInputs ?: return "UNAVAILABLE"
        val pendingIntent = replyAction.actionIntent ?: return "UNAVAILABLE"

        cache[conversationIdentifier] = CachedReplyTarget(
            notificationKey = sbn.key,
            conversationIdentifier = conversationIdentifier,
            actionIntent = pendingIntent,
            remoteInputs = remoteInputs,
            cachedAtMs = System.currentTimeMillis(),
            postTimeMs = sbn.postTime
        )
        return "AVAILABLE"
    }

    fun removeByNotificationKey(notificationKey: String, postTimeMs: Long = Long.MAX_VALUE) {
        cache.entries.removeIf {
            ReplyCacheLogic.shouldEvictOnRemoval(
                cachedNotificationKey = it.value.notificationKey,
                cachedPostTimeMs = it.value.postTimeMs,
                removedNotificationKey = notificationKey,
                removedPostTimeMs = postTimeMs
            )
        }
    }

    fun getReplyActionState(conversationIdentifier: String?, nowMs: Long = System.currentTimeMillis()): String {
        if (conversationIdentifier.isNullOrBlank()) return "UNAVAILABLE"
        val target = cache[conversationIdentifier] ?: return "UNAVAILABLE"
        if (ReplyCacheLogic.isExpired(target.cachedAtMs, nowMs)) {
            cache.remove(conversationIdentifier)
            return "EXPIRED"
        }
        return "AVAILABLE"
    }

    fun hasActiveReplyTarget(conversationIdentifier: String): Boolean {
        return getReplyActionState(conversationIdentifier) == "AVAILABLE"
    }

    fun wasReplyAlreadyAttempted(replyId: String): Boolean = handledReplyOutcomes.containsKey(replyId)

    fun executeReply(
        context: Context,
        conversationIdentifier: String,
        replyText: String,
        replyId: String? = null
    ): ReplyDispatchResult {
        if (!replyId.isNullOrBlank() && handledReplyOutcomes.containsKey(replyId)) {
            val prev = handledReplyOutcomes[replyId] ?: "failed"
            return ReplyDispatchResult(
                status = prev,
                failureReason = "Skipped duplicate local dispatch for replyId.",
                actionState = getReplyActionState(conversationIdentifier)
            )
        }

        val target = cache[conversationIdentifier]
            ?: return ReplyDispatchResult("expired", "No active reply notification cached.", "UNAVAILABLE")

        if (ReplyCacheLogic.isExpired(target.cachedAtMs, System.currentTimeMillis())) {
            cache.remove(conversationIdentifier)
            return ReplyDispatchResult("expired", "Cached reply action exceeded TTL.", "EXPIRED")
        }

        val primaryInput = target.remoteInputs.firstOrNull { it.allowFreeFormInput }
            ?: return ReplyDispatchResult("failed", "No free-form RemoteInput available.", "UNAVAILABLE")

        val fillInIntent = Intent()
        val resultsBundle = Bundle().apply {
            putCharSequence(primaryInput.resultKey, replyText)
        }
        RemoteInput.addResultsToIntent(target.remoteInputs, fillInIntent, resultsBundle)

        return try {
            if (!replyId.isNullOrBlank()) {
                handledReplyOutcomes[replyId] = "failed"
            }
            target.actionIntent.send(context, 0, fillInIntent)
            if (!replyId.isNullOrBlank()) {
                handledReplyOutcomes[replyId] = "accepted"
            }
            recentReplies[conversationIdentifier] = LastSentReply(
                replyText = replyText,
                sentAtMs = System.currentTimeMillis()
            )
            ReplyDispatchResult("accepted", null, "AVAILABLE")
        } catch (_: PendingIntent.CanceledException) {
            cache.remove(conversationIdentifier)
            if (!replyId.isNullOrBlank()) {
                handledReplyOutcomes[replyId] = "expired"
            }
            ReplyDispatchResult("expired", "WhatsApp reply PendingIntent was canceled or expired.", "EXPIRED")
        } catch (exc: Exception) {
            ReplyDispatchResult("failed", "Reply dispatch error: ${exc.javaClass.simpleName}", "UNAVAILABLE")
        }
    }
}
