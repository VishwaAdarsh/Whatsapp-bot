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
    val replyActions: List<ReplyActionMetadata>
)

object WhatsAppNotificationParser {

    fun isEligiblePackage(packageName: String?): Boolean {
        return packageName != null && BridgeConfig.SUPPORTED_WHATSAPP_PACKAGES.contains(packageName)
    }

    fun parseSnapshot(snapshot: RawNotificationSnapshot, deviceId: String): NormalizedBridgeEvent? {
        if (!isEligiblePackage(snapshot.packageName)) return null
        if (snapshot.isGroupSummary) return null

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
        val conversationId = snapshot.conversationTitle?.trim()?.takeIf { it.isNotEmpty() }
            ?: sender

        val metadata = mutableMapOf<String, String>()
        if (sender == null) metadata["missing_sender"] = "true"
        if (conversationId == null) metadata["missing_conversation"] = "true"
        if (isRedacted) metadata["redacted_or_empty"] = "true"
        if (isVoicePlaceholder) metadata["voice_note_detected"] = "true"

        val stableEventId = computeStableEventId(
            packageName = snapshot.packageName,
            key = snapshot.notificationKey,
            sender = sender.orEmpty(),
            text = if (isRedacted) "" else trimmedText.orEmpty(),
            postTimeMs = snapshot.postTimeMs
        )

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
            metadata = metadata
        )
    }

    fun extractSnapshot(sbn: StatusBarNotification): RawNotificationSnapshot {
        val notification = sbn.notification
        val extras = notification.extras ?: Bundle()
        val isGroupSummary = (notification.flags and Notification.FLAG_GROUP_SUMMARY) != 0

        val title = extras.getCharSequence(Notification.EXTRA_TITLE)?.toString()
        val text = extras.getCharSequence(Notification.EXTRA_TEXT)?.toString()
        val convTitle = extras.getCharSequence(Notification.EXTRA_CONVERSATION_TITLE)?.toString()
        val isGroup = extras.getBoolean(Notification.EXTRA_IS_GROUP_CONVERSATION, false)

        val (latestSender, latestMsg) = extractLatestMessagingStyleEntry(extras)

        val replyActions = (notification.actions ?: emptyArray()).mapIndexedNotNull { idx, action ->
            val remoteInputs = action.remoteInputs
            if (remoteInputs != null && remoteInputs.isNotEmpty()) {
                val supportsFreeForm = remoteInputs.any { it.allowFreeFormInput }
                ReplyActionMetadata(
                    actionKey = "action_$idx",
                    title = action.title?.toString() ?: "Reply",
                    supportsFreeForm = supportsFreeForm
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
            replyActions = replyActions
        )
    }

    @Suppress("DEPRECATION")
    private fun extractLatestMessagingStyleEntry(extras: Bundle): Pair<String?, String?> {
        val parcelables: Array<Parcelable>? = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            extras.getParcelableArray(Notification.EXTRA_MESSAGES, Parcelable::class.java)
        } else {
            extras.getParcelableArray(Notification.EXTRA_MESSAGES)
        }
        if (parcelables.isNullOrEmpty()) return null to null

        val last = parcelables.lastOrNull() as? Bundle ?: return null to null
        val text = last.getCharSequence("text")?.toString()
        val sender = last.getCharSequence("sender")?.toString()
            ?: if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                last.getParcelable<android.app.Person>("sender_person")?.name?.toString()
            } else {
                null
            }
        return sender to text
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
        // Use 5-minute bucket instead of exact millisecond postTimeMs so WhatsApp notification
        // re-posts of the exact same message produce the same deduplication eventId.
        val timeBucket = postTimeMs / 300_000L
        val raw = "$packageName|$key|$sender|$text|$timeBucket"
        val digest = MessageDigest.getInstance("SHA-256").digest(raw.toByteArray(Charsets.UTF_8))
        return digest.joinToString("") { "%02x".format(it) }.take(40)
    }
}
