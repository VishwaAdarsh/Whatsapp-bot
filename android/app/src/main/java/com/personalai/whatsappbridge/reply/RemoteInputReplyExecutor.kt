package com.personalai.whatsappbridge.reply

import android.app.PendingIntent
import android.app.RemoteInput
import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.service.notification.StatusBarNotification
import com.personalai.whatsappbridge.config.BridgeConfig
import java.util.concurrent.ConcurrentHashMap

data class CachedTargetEntry<T>(
    val eventId: String?,
    val notificationKey: String,
    val conversationIdentifier: String,
    val payload: T,
    val remoteInputResultKeys: List<String>,
    val cachedAtMs: Long,
    val postTimeMs: Long = cachedAtMs
)

data class PendingIntentTarget(
    val actionIntent: PendingIntent,
    val remoteInputs: Array<RemoteInput>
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
 * Pure JVM-testable cache state helpers (expiry, replacement, echo suppression without dropping valid fast follow-ups).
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
        val incoming = messageText?.trim().orEmpty()
        // Suppress blank transient updates during immediate burst OR exact self-echo within 60s.
        // Never suppress distinct non-empty incoming user messages solely by time window.
        if (elapsed < burstWindowMs && incoming.isEmpty()) return true
        return elapsed < echoWindowMs && incoming.isNotEmpty() && incoming == lastSent.replyText.trim()
    }
}

/**
 * Thread-safe event-correlated registry keeping exact event targets isolated from newer conversation
 * notifications while offering newest-first valid fallback targets if an earlier PendingIntent expires.
 */
class ReplyActionTargetRegistry<T>(
    private val ttlMs: Long = BridgeConfig.REPLY_CACHE_TTL_MS,
    private val maxPerConversation: Int = 8
) {
    private val eventTargets = ConcurrentHashMap<String, CachedTargetEntry<T>>()
    private val conversationTargets = ConcurrentHashMap<String, MutableList<CachedTargetEntry<T>>>()

    @Synchronized
    fun cacheTarget(
        eventId: String?,
        conversationIdentifier: String,
        notificationKey: String,
        postTimeMs: Long,
        payload: T,
        remoteInputResultKeys: List<String> = emptyList(),
        nowMs: Long = System.currentTimeMillis()
    ) {
        if (conversationIdentifier.isBlank()) return
        val entry = CachedTargetEntry(
            eventId = eventId?.takeIf { it.isNotBlank() },
            notificationKey = notificationKey,
            conversationIdentifier = conversationIdentifier,
            payload = payload,
            remoteInputResultKeys = remoteInputResultKeys,
            cachedAtMs = nowMs,
            postTimeMs = postTimeMs
        )
        if (entry.eventId != null) {
            eventTargets[entry.eventId] = entry
        }
        val list = conversationTargets.getOrPut(conversationIdentifier) { mutableListOf() }
        list.removeAll { it.notificationKey == notificationKey && it.postTimeMs == postTimeMs }
        list.add(0, entry)
        list.sortByDescending { it.postTimeMs }
        while (list.size > maxPerConversation) {
            list.removeAt(list.size - 1)
        }
    }

    @Synchronized
    fun selectCandidates(
        conversationIdentifier: String?,
        eventId: String? = null,
        nowMs: Long = System.currentTimeMillis()
    ): Pair<List<CachedTargetEntry<T>>, String> {
        if (conversationIdentifier.isNullOrBlank()) return emptyList<CachedTargetEntry<T>>() to "UNAVAILABLE"

        var sawExpired = false
        val ordered = mutableListOf<CachedTargetEntry<T>>()

        if (!eventId.isNullOrBlank()) {
            val specific = eventTargets[eventId]
            if (specific != null) {
                if (ReplyCacheLogic.isExpired(specific.cachedAtMs, nowMs, ttlMs)) {
                    eventTargets.remove(eventId)
                    sawExpired = true
                } else {
                    ordered.add(specific)
                }
            }
        }

        val convList = conversationTargets[conversationIdentifier]
        if (convList != null) {
            val iter = convList.iterator()
            while (iter.hasNext()) {
                val entry = iter.next()
                if (ReplyCacheLogic.isExpired(entry.cachedAtMs, nowMs, ttlMs)) {
                    iter.remove()
                    if (entry.eventId != null) {
                        eventTargets.remove(entry.eventId)
                    }
                    sawExpired = true
                } else if (ordered.none {
                        it.notificationKey == entry.notificationKey && it.postTimeMs == entry.postTimeMs
                    }
                ) {
                    ordered.add(entry)
                }
            }
        }

        return when {
            ordered.isNotEmpty() -> ordered to "AVAILABLE"
            sawExpired -> emptyList<CachedTargetEntry<T>>() to "EXPIRED"
            else -> emptyList<CachedTargetEntry<T>>() to "UNAVAILABLE"
        }
    }

    @Synchronized
    fun evictEntry(entry: CachedTargetEntry<T>) {
        if (entry.eventId != null) {
            eventTargets.remove(entry.eventId)
        }
        conversationTargets[entry.conversationIdentifier]?.removeIf {
            it.notificationKey == entry.notificationKey && it.postTimeMs == entry.postTimeMs
        }
    }

    @Synchronized
    fun removeByNotificationKey(notificationKey: String, postTimeMs: Long = Long.MAX_VALUE) {
        eventTargets.entries.removeIf {
            ReplyCacheLogic.shouldEvictOnRemoval(
                cachedNotificationKey = it.value.notificationKey,
                cachedPostTimeMs = it.value.postTimeMs,
                removedNotificationKey = notificationKey,
                removedPostTimeMs = postTimeMs
            )
        }
        conversationTargets.values.forEach { list ->
            list.removeIf {
                ReplyCacheLogic.shouldEvictOnRemoval(
                    cachedNotificationKey = it.notificationKey,
                    cachedPostTimeMs = it.postTimeMs,
                    removedNotificationKey = notificationKey,
                    removedPostTimeMs = postTimeMs
                )
            }
        }
    }

    @Synchronized
    fun clear() {
        eventTargets.clear()
        conversationTargets.clear()
    }
}

/**
 * Caches active WhatsApp RemoteInput reply actions correlated by eventId and conversation,
 * validates PendingIntent + free-form RemoteInput usability, prevents concurrent double dispatch,
 * and falls back to the freshest valid conversation action if an event-specific PendingIntent expired.
 */
object RemoteInputReplyExecutor {
    private val registry = ReplyActionTargetRegistry<PendingIntentTarget>()
    private val recentReplies = ConcurrentHashMap<String, LastSentReply>()
    private val handledReplyOutcomes = ConcurrentHashMap<String, String>()
    private val conversationLocks = ConcurrentHashMap<String, Any>()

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

    fun cacheFromNotification(
        sbn: StatusBarNotification,
        conversationIdentifier: String?,
        eventId: String? = null
    ): String {
        if (conversationIdentifier.isNullOrBlank()) return "UNAVAILABLE"
        val actions = sbn.notification.actions ?: return "UNAVAILABLE"
        val replyAction = actions.firstOrNull { action ->
            val inputs = action.remoteInputs
            inputs != null && inputs.any { it.allowFreeFormInput } && action.actionIntent != null
        } ?: return "UNAVAILABLE"

        val remoteInputs = replyAction.remoteInputs ?: return "UNAVAILABLE"
        val pendingIntent = replyAction.actionIntent ?: return "UNAVAILABLE"
        val resultKeys = remoteInputs.filter { it.allowFreeFormInput }.mapNotNull { it.resultKey }

        registry.cacheTarget(
            eventId = eventId,
            conversationIdentifier = conversationIdentifier,
            notificationKey = sbn.key,
            postTimeMs = sbn.postTime,
            payload = PendingIntentTarget(actionIntent = pendingIntent, remoteInputs = remoteInputs),
            remoteInputResultKeys = resultKeys,
            nowMs = System.currentTimeMillis()
        )
        return "AVAILABLE"
    }

    fun removeByNotificationKey(notificationKey: String, postTimeMs: Long = Long.MAX_VALUE) {
        registry.removeByNotificationKey(notificationKey, postTimeMs)
    }

    fun getReplyActionState(
        conversationIdentifier: String?,
        nowMs: Long = System.currentTimeMillis(),
        eventId: String? = null
    ): String {
        val (_, state) = registry.selectCandidates(conversationIdentifier, eventId, nowMs)
        return state
    }

    fun hasActiveReplyTarget(conversationIdentifier: String, eventId: String? = null): Boolean {
        return getReplyActionState(conversationIdentifier, eventId = eventId) == "AVAILABLE"
    }

    fun wasReplyAlreadyAttempted(replyId: String): Boolean = handledReplyOutcomes.containsKey(replyId)

    fun executeReply(
        context: Context,
        conversationIdentifier: String,
        replyText: String,
        replyId: String? = null,
        eventId: String? = null
    ): ReplyDispatchResult {
        if (!replyId.isNullOrBlank()) {
            val prev = handledReplyOutcomes.putIfAbsent(replyId, "dispatching")
            if (prev != null) {
                return ReplyDispatchResult(
                    status = if (prev == "dispatching") "accepted" else prev,
                    failureReason = "Skipped duplicate concurrent/local dispatch for replyId.",
                    actionState = getReplyActionState(conversationIdentifier, eventId = eventId)
                )
            }
        }

        val lock = conversationLocks.computeIfAbsent(conversationIdentifier) { Any() }
        synchronized(lock) {
            val (candidates, state) = registry.selectCandidates(conversationIdentifier, eventId)
            if (candidates.isEmpty()) {
                if (!replyId.isNullOrBlank()) {
                    handledReplyOutcomes[replyId] = "expired"
                }
                return ReplyDispatchResult(
                    status = "expired",
                    failureReason = if (state == "EXPIRED") {
                        "Cached reply action exceeded TTL."
                    } else {
                        "No active reply notification cached."
                    },
                    actionState = state
                )
            }

            var lastFailure: ReplyDispatchResult? = null
            for (target in candidates) {
                val primaryInput = target.payload.remoteInputs.firstOrNull { it.allowFreeFormInput }
                if (primaryInput == null) {
                    lastFailure = ReplyDispatchResult("failed", "No free-form RemoteInput available.", "UNAVAILABLE")
                    continue
                }

                val fillInIntent = Intent()
                val resultsBundle = Bundle().apply {
                    putCharSequence(primaryInput.resultKey, replyText)
                }
                RemoteInput.addResultsToIntent(target.payload.remoteInputs, fillInIntent, resultsBundle)

                try {
                    target.payload.actionIntent.send(context, 0, fillInIntent)
                    if (!replyId.isNullOrBlank()) {
                        handledReplyOutcomes[replyId] = "accepted"
                    }
                    recentReplies[conversationIdentifier] = LastSentReply(
                        replyText = replyText,
                        sentAtMs = System.currentTimeMillis()
                    )
                    return ReplyDispatchResult("accepted", null, "AVAILABLE")
                } catch (_: PendingIntent.CanceledException) {
                    registry.evictEntry(target)
                    lastFailure = ReplyDispatchResult(
                        status = "expired",
                        failureReason = "WhatsApp reply PendingIntent was canceled or expired.",
                        actionState = "EXPIRED"
                    )
                } catch (exc: Exception) {
                    if (!replyId.isNullOrBlank()) {
                        handledReplyOutcomes[replyId] = "failed"
                    }
                    return ReplyDispatchResult(
                        status = "failed",
                        failureReason = "Reply dispatch error: ${exc.javaClass.simpleName}",
                        actionState = "UNAVAILABLE"
                    )
                }
            }

            val finalRes = lastFailure ?: ReplyDispatchResult("expired", "No usable reply target available.", "EXPIRED")
            if (!replyId.isNullOrBlank()) {
                handledReplyOutcomes[replyId] = finalRes.status
            }
            return finalRes
        }
    }
}
