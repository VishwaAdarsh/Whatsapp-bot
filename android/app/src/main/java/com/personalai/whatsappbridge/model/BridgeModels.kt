package com.personalai.whatsappbridge.model

import org.json.JSONArray
import org.json.JSONObject

data class ReplyActionMetadata(
    val actionKey: String,
    val title: String,
    val supportsFreeForm: Boolean = true,
    val hasPendingIntent: Boolean = true
) {
    fun isUsable(): Boolean = supportsFreeForm && hasPendingIntent

    fun toJson(): JSONObject = JSONObject().apply {
        put("action_key", actionKey)
        put("title", title)
        put("supports_free_form", supportsFreeForm)
        put("has_pending_intent", hasPendingIntent)
    }
}

data class NormalizedBridgeEvent(
    val eventId: String,
    val deviceId: String,
    val sourceApplication: String,
    val conversationIdentifier: String?,
    val senderDisplayName: String?,
    val messageText: String?,
    val eventTimestampIso: String,
    val eventType: String,
    val isGroup: Boolean,
    val isRedacted: Boolean,
    val availableReplyActions: List<ReplyActionMetadata>,
    val metadata: Map<String, String>,
    val traceId: String = ""
) {
    fun toJson(): JSONObject = JSONObject().apply {
        put("event_id", eventId)
        put("device_id", deviceId)
        put("source_application", sourceApplication)
        if (conversationIdentifier != null) put("conversation_identifier", conversationIdentifier)
        if (senderDisplayName != null) put("sender_display_name", senderDisplayName)
        if (messageText != null) put("message_text", messageText)
        put("event_timestamp", eventTimestampIso)
        put("event_type", eventType)
        put("is_group", isGroup)
        put("is_redacted", isRedacted)
        put("available_reply_actions", JSONArray().apply {
            availableReplyActions.forEach { put(it.toJson()) }
        })
        put("metadata", JSONObject(metadata))
        if (traceId.isNotEmpty()) put("trace_id", traceId)
    }
}

data class DeviceCredentials(
    val baseUrl: String,
    val deviceId: String,
    val deviceToken: String
)
