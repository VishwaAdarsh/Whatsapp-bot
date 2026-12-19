package com.personalai.whatsappbridge.diagnostics

import android.content.Context
import android.content.Intent
import com.personalai.whatsappbridge.config.BridgeConfig
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter

data class DiagnosticsSnapshot(
    val listenerConnected: Boolean = false,
    val listenerChangedAtMs: Long = 0L,
    val devicePaired: Boolean = false,
    val backendReachable: Boolean? = null,
    val databaseStatus: String = "Unknown",
    val lastNotificationAtMs: Long = 0L,
    val lastEventDeliveryAtMs: Long = 0L,
    val lastEventHttpCode: Int = 0,
    val lastTraceId: String = "",
    val lastEventDecision: String = "None",
    val skipOrFailureReason: String = "None",
    val lastReplyAttemptAtMs: Long = 0L,
    val replyActionState: String = "UNAVAILABLE",
    val workerStatus: String = "Idle",
    val lastSuccessfulReplyAtMs: Long = 0L
)

object BridgeDiagnosticsFormatter {
    private val formatter: DateTimeFormatter = DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss z")

    fun formatTimestamp(epochMs: Long, zoneId: ZoneId = ZoneId.systemDefault()): String {
        if (epochMs <= 0L) return "Never"
        return formatter.withZone(zoneId).format(Instant.ofEpochMilli(epochMs))
    }

    fun formatSnapshot(s: DiagnosticsSnapshot, zoneId: ZoneId = ZoneId.systemDefault()): String {
        val listenerStr = if (s.listenerConnected) "Connected" else "Disconnected"
        val pairStr = if (s.devicePaired) "Paired" else "Unpaired"
        val backendStr = when (s.backendReachable) {
            true -> "Reachable"
            false -> "Unreachable"
            null -> "Unchecked"
        }
        val httpStr = if (s.lastEventHttpCode > 0) "HTTP ${s.lastEventHttpCode}" else "No request / Net err"
        return buildString {
            appendLine("Listener: $listenerStr (${formatTimestamp(s.listenerChangedAtMs, zoneId)})")
            appendLine("Device pairing: $pairStr")
            appendLine("Backend: $backendStr | Database: ${s.databaseStatus}")
            appendLine("Last notification: ${formatTimestamp(s.lastNotificationAtMs, zoneId)}")
            appendLine("Last event delivery: ${formatTimestamp(s.lastEventDeliveryAtMs, zoneId)} ($httpStr)")
            appendLine("Last event decision: ${s.lastEventDecision} | Trace: ${s.lastTraceId.ifEmpty { "-" }}")
            appendLine("Skip reason: ${s.skipOrFailureReason}")
            appendLine("Last reply attempt: ${formatTimestamp(s.lastReplyAttemptAtMs, zoneId)}")
            appendLine("Reply action: ${s.replyActionState}")
            appendLine("Worker: ${s.workerStatus}")
            append("Last successful reply: ${formatTimestamp(s.lastSuccessfulReplyAtMs, zoneId)}")
        }
    }
}

/**
 * Persistent non-secret operational diagnostics stored in SharedPreferences
 * so status survives Android process recreation without storing message contents or tokens.
 */
class BridgeDiagnosticsStore(context: Context) {
    private val appContext = context.applicationContext
    private val prefs = appContext.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)

    fun load(): DiagnosticsSnapshot = DiagnosticsSnapshot(
        listenerConnected = prefs.getBoolean(K_LISTENER_CONN, false),
        listenerChangedAtMs = prefs.getLong(K_LISTENER_AT, 0L),
        devicePaired = prefs.getBoolean(K_PAIRED, false),
        backendReachable = when (prefs.getInt(K_BACKEND_REACH, -1)) {
            1 -> true
            0 -> false
            else -> null
        },
        databaseStatus = prefs.getString(K_DB_STATUS, "Unknown") ?: "Unknown",
        lastNotificationAtMs = prefs.getLong(K_LAST_NOTIF_AT, 0L),
        lastEventDeliveryAtMs = prefs.getLong(K_LAST_DELIV_AT, 0L),
        lastEventHttpCode = prefs.getInt(K_LAST_HTTP, 0),
        lastTraceId = prefs.getString(K_TRACE_ID, "") ?: "",
        lastEventDecision = prefs.getString(K_DECISION, "None") ?: "None",
        skipOrFailureReason = prefs.getString(K_REASON, "None") ?: "None",
        lastReplyAttemptAtMs = prefs.getLong(K_LAST_REPLY_AT, 0L),
        replyActionState = prefs.getString(K_ACTION_STATE, "UNAVAILABLE") ?: "UNAVAILABLE",
        workerStatus = prefs.getString(K_WORKER_STATUS, "Idle") ?: "Idle",
        lastSuccessfulReplyAtMs = prefs.getLong(K_LAST_OK_REPLY_AT, 0L)
    )

    fun updateListenerState(connected: Boolean, nowMs: Long = System.currentTimeMillis()) {
        prefs.edit()
            .putBoolean(K_LISTENER_CONN, connected)
            .putLong(K_LISTENER_AT, nowMs)
            .apply()
        notifyUi()
    }

    fun updatePairingState(paired: Boolean) {
        prefs.edit().putBoolean(K_PAIRED, paired).apply()
        notifyUi()
    }

    fun updateBackendHealth(reachable: Boolean, databaseConnected: Boolean?) {
        val dbText = when (databaseConnected) {
            true -> "Connected"
            false -> "Disconnected"
            null -> "Unknown"
        }
        prefs.edit()
            .putInt(K_BACKEND_REACH, if (reachable) 1 else 0)
            .putString(K_DB_STATUS, dbText)
            .apply()
        notifyUi()
    }

    fun recordNotificationSeen(actionState: String, nowMs: Long = System.currentTimeMillis()) {
        prefs.edit()
            .putLong(K_LAST_NOTIF_AT, nowMs)
            .putString(K_ACTION_STATE, actionState)
            .apply()
        notifyUi()
    }

    fun recordEventDelivery(
        httpCode: Int,
        backendReachable: Boolean,
        traceId: String,
        decision: String,
        reasonCode: String,
        nowMs: Long = System.currentTimeMillis()
    ) {
        prefs.edit()
            .putLong(K_LAST_DELIV_AT, nowMs)
            .putInt(K_LAST_HTTP, httpCode)
            .putInt(K_BACKEND_REACH, if (backendReachable) 1 else 0)
            .putString(K_TRACE_ID, traceId)
            .putString(K_DECISION, decision)
            .putString(K_REASON, reasonCode)
            .apply()
        notifyUi()
    }

    fun recordReplyDispatch(
        dispatchStatus: String,
        actionState: String,
        reasonCode: String,
        nowMs: Long = System.currentTimeMillis()
    ) {
        val editor = prefs.edit()
            .putLong(K_LAST_REPLY_AT, nowMs)
            .putString(K_ACTION_STATE, actionState)
            .putString(K_REASON, reasonCode)
        if (dispatchStatus == "accepted" || dispatchStatus == "DISPATCHED") {
            editor.putLong(K_LAST_OK_REPLY_AT, nowMs)
        }
        editor.apply()
        notifyUi()
    }

    fun updateWorkerStatus(statusText: String) {
        prefs.edit().putString(K_WORKER_STATUS, statusText).apply()
        notifyUi()
    }

    fun markReplyIdHandled(replyId: String, status: String) {
        prefs.edit().putString("reply_handled_$replyId", status).apply()
    }

    fun getHandledReplyStatus(replyId: String): String? {
        return prefs.getString("reply_handled_$replyId", null)
    }

    fun markEventSubmitted(eventId: String) {
        synchronized(submittedEventsLock) {
            val current = prefs.getString(K_SUBMITTED_EVENTS, "").orEmpty()
            val updated = SubmittedEventRing.append(current, eventId)
            prefs.edit().putString(K_SUBMITTED_EVENTS, updated).apply()
        }
    }

    fun wasEventSubmitted(eventId: String): Boolean {
        synchronized(submittedEventsLock) {
            val current = prefs.getString(K_SUBMITTED_EVENTS, "").orEmpty()
            return SubmittedEventRing.contains(current, eventId)
        }
    }

    private fun notifyUi() {
        try {
            appContext.sendBroadcast(Intent(BridgeConfig.ACTION_DIAGNOSTICS_CHANGED).setPackage(appContext.packageName))
        } catch (_: Throwable) {
            // Safe no-op in tests or restricted contexts
        }
    }

    companion object {
        private const val PREFS_NAME = "whatsapp_bridge_diagnostics_prefs"
        private const val K_LISTENER_CONN = "listener_conn"
        private const val K_LISTENER_AT = "listener_at"
        private const val K_PAIRED = "paired"
        private const val K_BACKEND_REACH = "backend_reach"
        private const val K_DB_STATUS = "db_status"
        private const val K_LAST_NOTIF_AT = "last_notif_at"
        private const val K_LAST_DELIV_AT = "last_deliv_at"
        private const val K_LAST_HTTP = "last_http"
        private const val K_TRACE_ID = "trace_id"
        private const val K_DECISION = "decision"
        private const val K_REASON = "reason"
        private const val K_LAST_REPLY_AT = "last_reply_at"
        private const val K_ACTION_STATE = "action_state"
        private const val K_WORKER_STATUS = "worker_status"
        private const val K_LAST_OK_REPLY_AT = "last_ok_reply_at"
        private const val K_SUBMITTED_EVENTS = "submitted_events_ring"
        private val submittedEventsLock = Any()
    }
}

/**
 * Pure JVM-testable bounded FIFO buffer of submitted notification event IDs.
 */
object SubmittedEventRing {
    const val MAX_ENTRIES = 64

    fun append(serialized: String, eventId: String, maxSize: Int = MAX_ENTRIES): String {
        val cleanId = eventId.replace("\n", "").trim()
        if (cleanId.isEmpty() || maxSize <= 0) return if (maxSize <= 0) "" else serialized
        val items = serialized
            .lineSequence()
            .map { it.trim() }
            .filter { it.isNotEmpty() && it != cleanId }
            .toMutableList()
        items.add(cleanId)
        val overflow = (items.size - maxSize).coerceAtLeast(0)
        val trimmed = if (overflow > 0) items.drop(overflow) else items
        return trimmed.joinToString("\n")
    }

    fun contains(serialized: String, eventId: String): Boolean {
        val cleanId = eventId.replace("\n", "").trim()
        if (cleanId.isEmpty()) return false
        return serialized.lineSequence().any { it.trim() == cleanId }
    }
}
