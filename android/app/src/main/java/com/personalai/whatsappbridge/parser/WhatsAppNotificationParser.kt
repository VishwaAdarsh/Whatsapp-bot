package com.personalai.whatsappbridge.parser

import android.app.Notification
import android.os.Build
import android.os.Bundle
import android.os.Parcelable
import android.service.notification.StatusBarNotification
import com.personalai.whatsappbridge.config.BridgeConfig
import com.personalai.whatsappbridge.model.NormalizedBridgeEvent
import com.personalai.whatsappbridge.model.ReplyActionMetadata
import java.security.MessageDigest
import java.time.Instant
import java.util.UUID

data class RawNotificationSnapshot(
    val packageName: String,
    val notificationKey: String,
    val postTimeMs: Long,
    val isGroupSummary: Boolean,
    val title: String?,
    val text: String?,
    val conversationTitle: String?,
    val isGroupConversation: Boolean,
    val latestSenderName: String?,
    val latestMessageText: String?,
    val replyActions: List<ReplyActionMetadata>,
    val latestMessageTimeMs: Long? = null,
    val isOngoingProgress: Boolean = false
)

object WhatsAppNotificationParser {

    fun isEligiblePackage(packageName: String?): Boolean {
        return packageName != null && BridgeConfig.SUPPORTED_WHATSAPP_PACKAGES.contains(packageName)
    }

    fun hasUsableReplyAction(actions: List<ReplyActionMetadata>): Boolean {
        return actions.any { it.isUsable() }
    }

    fun parseSnapshot(snapshot: RawNotificationSnapshot, deviceId: String): NormalizedBridgeEvent? {
        if (!isEligiblePackage(snapshot.packageName)) return null
        if (snapshot.isGroupSummary || snapshot.isOngoingProgress) return null

        val rawText = snapshot.latestMessageText ?: snapshot.text
        val trimmedText = rawText?.trim()
        val isVoicePlaceholder = !trimmedText.isNullOrEmpty() && isVoiceNotificationPlaceholder(trimmedText)
        val isRedacted = trimmedText.isNullOrEmpty() || isGenericRedactedPlaceholder(trimmedText)

        val sender = snapshot.latestSenderName?.trim()?.takeIf { it.isNotEmpty() }
            ?: snapshot.title?.trim()?.takeIf { it.isNotEmpty() }
        // Ignore self-echo notifications ("You" / "You: ...") triggered after RemoteInput replies
        if (sender.equals("You", ignoreCase = true) ||
            (trimmedText != null && trimmedText.startsWith("You:", ignoreCase = true))
        ) {
            return null
        }
        // Ignore WhatsApp UI progress / system alerts, deleted messages, calls, and emoji reactions
        val titleTrimmed = snapshot.title?.trim()
        val convTitleTrimmed = snapshot.conversationTitle?.trim()
        if ((trimmedText != null && isIgnoredSystemOrReactionNotification(trimmedText)) ||
            (titleTrimmed != null && isIgnoredUiOrProgressTitle(titleTrimmed)) ||
            (convTitleTrimmed != null && isIgnoredUiOrProgressTitle(convTitleTrimmed))
        ) {
            return null
        }
        val conversationId = snapshot.conversationTitle?.trim()?.takeIf { it.isNotEmpty() }
            ?: sender

        val metadata = mutableMapOf<String, String>()
        if (sender == null) metadata["missing_sender"] = "true"
        if (conversationId == null) metadata["missing_conversation"] = "true"
        if (isRedacted) metadata["redacted_or_empty"] = "true"
        if (isVoicePlaceholder) metadata["voice_note_detected"] = "true"
        val usableCount = snapshot.replyActions.count { it.isUsable() }
        metadata["usable_reply_actions"] = usableCount.toString()

        val messageTimeMs = snapshot.latestMessageTimeMs ?: snapshot.postTimeMs
        val stableEventId = computeStableEventId(
            packageName = snapshot.packageName,
            key = snapshot.notificationKey,
            sender = sender.orEmpty(),
            text = if (isRedacted) "" else trimmedText.orEmpty(),
            postTimeMs = messageTimeMs
        )
        val traceId = "tr-" + UUID.randomUUID().toString().replace("-", "").take(16)

        return NormalizedBridgeEvent(
            eventId = stableEventId,
            deviceId = deviceId,
            sourceApplication = snapshot.packageName,
            conversationIdentifier = conversationId,
            senderDisplayName = sender,
            messageText = if (isRedacted) null else trimmedText,
            eventTimestampIso = Instant.ofEpochMilli(snapshot.postTimeMs).toString(),
            eventType = "notification_posted",
            isGroup = snapshot.isGroupConversation,
            isRedacted = isRedacted,
            availableReplyActions = snapshot.replyActions,
            metadata = metadata,
            traceId = traceId
        )
    }

    fun extractSnapshot(sbn: StatusBarNotification): RawNotificationSnapshot {
        val notification = sbn.notification
        val extras = notification.extras ?: Bundle()
        val isGroupSummary = (notification.flags and Notification.FLAG_GROUP_SUMMARY) != 0
        val isOngoingProgress =
            ((notification.flags and Notification.FLAG_ONGOING_EVENT) != 0) ||
                notification.category == Notification.CATEGORY_PROGRESS

        val title = extras.getCharSequence(Notification.EXTRA_TITLE)?.toString()
        val text = extras.getCharSequence(Notification.EXTRA_TEXT)?.toString()
        val convTitle = extras.getCharSequence(Notification.EXTRA_CONVERSATION_TITLE)?.toString()
        val isGroup = extras.getBoolean(Notification.EXTRA_IS_GROUP_CONVERSATION, false)

        val (latestSender, latestMsg, latestTimeMs) = extractLatestMessagingStyleEntry(extras)

        val replyActions = (notification.actions ?: emptyArray()).mapIndexedNotNull { idx, action ->
            val remoteInputs = action.remoteInputs
            if (remoteInputs != null && remoteInputs.isNotEmpty()) {
                val supportsFreeForm = remoteInputs.any { it.allowFreeFormInput }
                val hasIntent = action.actionIntent != null
                ReplyActionMetadata(
                    actionKey = "action_$idx",
                    title = action.title?.toString() ?: "Reply",
                    supportsFreeForm = supportsFreeForm,
                    hasPendingIntent = hasIntent
                )
            } else {
                null
            }
        }

        return RawNotificationSnapshot(
            packageName = sbn.packageName,
            notificationKey = sbn.key,
            postTimeMs = sbn.postTime,
            isGroupSummary = isGroupSummary,
            title = title,
            text = text,
            conversationTitle = convTitle,
            isGroupConversation = isGroup,
            latestSenderName = latestSender,
            latestMessageText = latestMsg,
            replyActions = replyActions,
            latestMessageTimeMs = latestTimeMs,
            isOngoingProgress = isOngoingProgress
        )
    }

    @Suppress("DEPRECATION")
    private fun extractLatestMessagingStyleEntry(extras: Bundle): Triple<String?, String?, Long?> {
        val parcelables: Array<Parcelable>? = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            extras.getParcelableArray(Notification.EXTRA_MESSAGES, Parcelable::class.java)
        } else {
            extras.getParcelableArray(Notification.EXTRA_MESSAGES)
        }
        if (parcelables.isNullOrEmpty()) return Triple(null, null, null)

        val last = parcelables.lastOrNull() as? Bundle ?: return Triple(null, null, null)
        val text = last.getCharSequence("text")?.toString()
        val sender = last.getCharSequence("sender")?.toString()
            ?: if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                last.getParcelable<android.app.Person>("sender_person")?.name?.toString()
            } else {
                null
            }
        val msgTime = last.getLong("time", 0L).takeIf { it > 0L }
        return Triple(sender, text, msgTime)
    }

    internal fun isIgnoredSystemOrReactionNotification(text: String): Boolean {
        val lower = text.trim().lowercase()
        if (lower in setOf(
                "checking for new messages",
                "checking for new calls",
                "calling…",
                "calling...",
                "ringing…",
                "ringing...",
                "connecting…",
                "connecting...",
                "whatsapp voice call",
                "whatsapp video call",
                "ongoing voice call",
                "ongoing video call",
                "incoming voice call",
                "incoming video call",
                "missed voice call",
                "missed video call",
                "this message was deleted",
                "you deleted this message",
                "waiting for this message",
                "backup in progress",
                "finished backup"
            )
        ) {
            return true
        }
        return lower.startsWith("reacted ") && lower.contains(" to ")
    }

    internal fun isIgnoredUiOrProgressTitle(title: String): Boolean {
        val lower = title.trim().lowercase()
        return lower.startsWith("deleting selected chat") ||
            lower.startsWith("deleting message") ||
            lower.startsWith("backing up message") ||
            lower.startsWith("restoring message") ||
            lower == "whatsapp backup"
    }

    internal fun isGenericRedactedPlaceholder(text: String): Boolean {
        val lower = text.lowercase()
        return lower == "new message" ||
            lower == "contents hidden" ||
            lower.matches(Regex("^\\d+ new messages?$"))
    }

    internal fun isVoiceNotificationPlaceholder(text: String): Boolean {
        val lower = text.lowercase()
        return lower.contains("voice message") || lower.contains("audio (")
    }

    internal fun computeStableEventId(
        packageName: String,
        key: String,
        sender: String,
        text: String,
        postTimeMs: Long
    ): String {
        // Key by exact message timestamp so WhatsApp re-posts deduplicate cleanly,
        // while a user repeating short words ("Okay", "Yes", "Hii") seconds later gets a new eventId.
        val raw = "$packageName|$key|$sender|$text|$postTimeMs"
        val digest = MessageDigest.getInstance("SHA-256").digest(raw.toByteArray(Charsets.UTF_8))
        return digest.joinToString("") { "%02x".format(it) }.take(40)
    }
}
