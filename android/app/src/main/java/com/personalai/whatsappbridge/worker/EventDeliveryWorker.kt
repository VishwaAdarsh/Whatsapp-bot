package com.personalai.whatsappbridge.worker

import android.content.Context
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.Data
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.OutOfQuotaPolicy
import androidx.work.WorkManager
import androidx.work.Worker
import androidx.work.WorkerParameters
import com.personalai.whatsappbridge.config.BridgeConfig
import com.personalai.whatsappbridge.diagnostics.BridgeDiagnosticsFormatter
import com.personalai.whatsappbridge.diagnostics.BridgeDiagnosticsStore
import com.personalai.whatsappbridge.model.DeviceCredentials
import com.personalai.whatsappbridge.network.ApiResult
import com.personalai.whatsappbridge.network.BridgeApiClient
import com.personalai.whatsappbridge.reply.RemoteInputReplyExecutor
import com.personalai.whatsappbridge.security.DeviceCredentialStore
import org.json.JSONObject
import java.util.concurrent.TimeUnit

enum class DeliveryOutcome { DONE, RETRY, FAILED }

data class ParsedBackendAck(
    val outcome: DeliveryOutcome,
    val httpCode: Int,
    val backendReachable: Boolean,
    val traceId: String,
    val eventStatus: String,
    val decisionStatus: String,
    val reasonCode: String,
    val replyId: String,
    val replyText: String,
    val conversationId: String
)

/**
 * Pure JVM-testable evaluation logic for backend acknowledgements, error bodies, and retry decisions.
 */
object EventDeliveryEvaluator {
    private fun optNonNull(obj: JSONObject?, key: String): String {
        if (obj == null || obj.isNull(key)) return ""
        return obj.optString(key).orEmpty()
    }

    fun evaluateResponse(res: ApiResult<JSONObject>): ParsedBackendAck {
        val data = res.data
        val decisionObj = data?.optJSONObject("reply_decision")
        val traceId = optNonNull(data, "trace_id")
        val evtStatus = optNonNull(data, "status").ifEmpty { if (res.ok) "ok" else "failed" }
        val decisionStatus = optNonNull(decisionObj, "status").ifEmpty {
            if (res.ok) {
                if (optNonNull(data, "pending_reply_id").isNotEmpty()) "queued" else "skipped"
            } else {
                "failed"
            }
        }
        val reasonCode = optNonNull(decisionObj, "reason_code").ifEmpty {
            if (res.ok) "UNKNOWN" else (res.error ?: "HTTP_${res.code}")
        }
        val outcome = when {
            res.ok -> DeliveryOutcome.DONE
            res.code == 0 || res.code == 429 || res.code >= 500 -> DeliveryOutcome.RETRY
            else -> DeliveryOutcome.FAILED
        }
        return ParsedBackendAck(
            outcome = outcome,
            httpCode = res.code,
            backendReachable = res.code != 0,
            traceId = traceId,
            eventStatus = evtStatus,
            decisionStatus = decisionStatus.uppercase(),
            reasonCode = reasonCode,
            replyId = optNonNull(data, "pending_reply_id"),
            replyText = optNonNull(data, "pending_reply_text"),
            conversationId = optNonNull(data, "conversation_identifier")
        )
    }

    fun classifyAttempt(outcome: DeliveryOutcome, runAttemptCount: Int, maxAttempts: Int = BridgeConfig.MAX_DELIVERY_ATTEMPTS): Pair<DeliveryOutcome, String> {
        return when (outcome) {
            DeliveryOutcome.DONE -> DeliveryOutcome.DONE to "DONE"
            DeliveryOutcome.RETRY -> {
                if (runAttemptCount + 1 >= maxAttempts) {
                    DeliveryOutcome.FAILED to "FAILED_MAX_ATTEMPTS ($maxAttempts)"
                } else {
                    DeliveryOutcome.RETRY to "RETRY_SCHEDULED (attempt ${runAttemptCount + 1}/$maxAttempts)"
                }
            }
            DeliveryOutcome.FAILED -> DeliveryOutcome.FAILED to "FAILED_PERMANENT"
        }
    }

    fun parseIsoTimestampMs(isoText: String?): Long? {
        val raw = isoText?.trim().orEmpty()
        if (raw.isEmpty()) return null
        return try {
            java.time.OffsetDateTime.parse(raw).toInstant().toEpochMilli()
        } catch (_: Throwable) {
            try {
                java.time.LocalDateTime.parse(raw).toInstant(java.time.ZoneOffset.UTC).toEpochMilli()
            } catch (_: Throwable) {
                null
            }
        }
    }

    fun isPendingReplyStale(
        createdAtIso: String?,
        nowMs: Long = System.currentTimeMillis(),
        ttlMs: Long = BridgeConfig.REPLY_CACHE_TTL_MS
    ): Boolean {
        val createdMs = parseIsoTimestampMs(createdAtIso) ?: return false
        return (nowMs - createdMs) > ttlMs
    }
}

/**
 * Persistent WorkManager delivery worker that retries temporary network / 429 / 5xx failures
 * with bounded exponential backoff, idempotent event_id keys, and persistent diagnostics.
 */
class EventDeliveryWorker(
    appContext: Context,
    params: WorkerParameters
) : Worker(appContext, params) {

    override fun doWork(): Result {
        val eventJson = inputData.getString(KEY_EVENT_JSON) ?: return Result.failure()
        val store = DeviceCredentialStore(applicationContext)
        val diagStore = BridgeDiagnosticsStore(applicationContext)
        if (store.isPaused()) {
            diagStore.updateWorkerStatus("Skipped (Bridge paused)")
            return Result.success()
        }
        val creds = store.loadCredentials() ?: run {
            diagStore.updateWorkerStatus("Retry pending pairing")
            return Result.retry()
        }

        val rawOutcome = deliverNow(applicationContext, creds, eventJson, fromWorker = true)
        val (boundedOutcome, workerLabel) = EventDeliveryEvaluator.classifyAttempt(rawOutcome, runAttemptCount)
        diagStore.updateWorkerStatus(workerLabel)
        return when (boundedOutcome) {
            DeliveryOutcome.DONE -> Result.success()
            DeliveryOutcome.RETRY -> Result.retry()
            DeliveryOutcome.FAILED -> Result.failure()
        }
    }

    companion object {
        private const val KEY_EVENT_JSON = "event_json"

        @Volatile
        var lastActivitySummary: String = "No events processed in this session yet."
            private set

        fun deliverNow(
            context: Context,
            creds: DeviceCredentials,
            eventJson: String,
            fromWorker: Boolean = false
        ): DeliveryOutcome {
            val parsedPayload = try {
                JSONObject(eventJson)
            } catch (_: Exception) {
                null
            }
            val payloadEventId = parsedPayload?.optString("event_id").orEmpty()
            val payloadTraceId = parsedPayload?.optString("trace_id").orEmpty()
            val diag = BridgeDiagnosticsStore(context)
            val client = BridgeApiClient()
            val response = client.sendEvent(creds, eventJson)
            val ack = EventDeliveryEvaluator.evaluateResponse(response)
            val effectiveTraceId = ack.traceId.ifEmpty { payloadTraceId }
            val effectiveEventId = payloadEventId

            diag.recordEventDelivery(
                httpCode = ack.httpCode,
                backendReachable = ack.backendReachable,
                traceId = effectiveTraceId,
                decision = ack.decisionStatus,
                reasonCode = if (ack.outcome == DeliveryOutcome.RETRY) "RETRY_SCHEDULED (${ack.reasonCode})" else ack.reasonCode
            )
            if (response.ok) {
                diag.updateBackendHealth(reachable = true, databaseConnected = true)
            } else if (ack.reasonCode == "DATABASE_READ_FAILED" || ack.reasonCode == "DATABASE_WRITE_FAILED") {
                diag.updateBackendHealth(reachable = true, databaseConnected = false)
            }

            if (response.ok) {
                if (effectiveEventId.isNotEmpty()) {
                    diag.markEventSubmitted(effectiveEventId)
                }
                if (ack.replyId.isNotEmpty() && ack.replyText.isNotEmpty() && ack.conversationId.isNotEmpty()) {
                    val dispatchStatus = executeAndReport(
                        context = context,
                        client = client,
                        creds = creds,
                        diag = diag,
                        replyId = ack.replyId,
                        convId = ack.conversationId,
                        replyText = ack.replyText,
                        traceId = effectiveTraceId,
                        eventId = effectiveEventId.ifEmpty { null }
                    )
                    lastActivitySummary = "Event: ${ack.eventStatus} | Decision: ${ack.reasonCode} | Reply: $dispatchStatus"
                } else {
                    lastActivitySummary = "Event: ${ack.eventStatus} | Decision: ${ack.decisionStatus} (${ack.reasonCode})"
                }
                if (!fromWorker) {
                    diag.updateWorkerStatus("Direct delivery OK")
                }
                drainPendingReplies(context, client, creds, diag, excludeReplyId = ack.replyId)
                return DeliveryOutcome.DONE
            }

            lastActivitySummary = "Backend delivery failed (HTTP ${ack.httpCode}): ${ack.reasonCode}"
            return ack.outcome
        }

        private fun executeAndReport(
            context: Context,
            client: BridgeApiClient,
            creds: DeviceCredentials,
            diag: BridgeDiagnosticsStore,
            replyId: String,
            convId: String,
            replyText: String,
            traceId: String,
            eventId: String? = null
        ): String {
            val persistedHandled = diag.getHandledReplyStatus(replyId)
            if (persistedHandled != null || RemoteInputReplyExecutor.wasReplyAlreadyAttempted(replyId)) {
                return persistedHandled ?: "accepted"
            }

            val dispatch = RemoteInputReplyExecutor.executeReply(
                context = context,
                conversationIdentifier = convId,
                replyText = replyText,
                replyId = replyId,
                eventId = eventId
            )
            diag.markReplyIdHandled(replyId, dispatch.status)
            val reason = when (dispatch.status) {
                "accepted" -> "REPLY_DISPATCHED"
                "expired" -> "REMOTE_INPUT_EXPIRED"
                else -> "REPLY_EXECUTION_FAILED"
            }
            diag.recordReplyDispatch(
                dispatchStatus = dispatch.status,
                actionState = dispatch.actionState,
                reasonCode = dispatch.failureReason?.let { "$reason ($it)" } ?: reason
            )
            client.reportReplyOutcome(
                creds = creds,
                replyId = replyId,
                status = dispatch.status,
                failureReason = dispatch.failureReason,
                traceId = traceId.ifEmpty { null }
            )
            return dispatch.status
        }

        fun drainPendingIfPaired(context: Context) {
            val store = DeviceCredentialStore(context)
            if (store.isPaused()) return
            val creds = store.loadCredentials() ?: return
            val diag = BridgeDiagnosticsStore(context)
            val client = BridgeApiClient()
            try {
                drainPendingReplies(context, client, creds, diag, excludeReplyId = "")
            } catch (_: Throwable) {
                // Opportunistic background drain; transient failures retry on next poll or event.
            }
        }

        private fun drainPendingReplies(
            context: Context,
            client: BridgeApiClient,
            creds: DeviceCredentials,
            diag: BridgeDiagnosticsStore,
            excludeReplyId: String
        ) {
            val pending = client.fetchPendingReplies(creds)
            val arr = pending.data ?: return
            for (i in 0 until arr.length()) {
                val item = arr.optJSONObject(i) ?: continue
                val rid = item.optString("reply_id").orEmpty()
                val conv = item.optString("conversation_identifier").orEmpty()
                val text = item.optString("reply_text").orEmpty()
                val tr = item.optString("trace_id").orEmpty()
                val evtId = item.optString("event_id").orEmpty().ifEmpty { null }
                val createdAt = item.optString("created_at").orEmpty()
                if (rid.isEmpty() || rid == excludeReplyId || conv.isEmpty() || text.isEmpty()) continue
                if (RemoteInputReplyExecutor.hasActiveReplyTarget(conv, eventId = evtId)) {
                    executeAndReport(context, client, creds, diag, rid, conv, text, tr, eventId = evtId)
                } else if (EventDeliveryEvaluator.isPendingReplyStale(createdAt)) {
                    diag.markReplyIdHandled(rid, "expired")
                    client.reportReplyOutcome(
                        creds = creds,
                        replyId = rid,
                        status = "expired",
                        failureReason = "REMOTE_INPUT_EXPIRED_STALE",
                        traceId = tr.ifEmpty { null }
                    )
                }
            }
        }

        fun enqueue(context: Context, eventId: String, eventJson: String) {
            BridgeDiagnosticsStore(context).updateWorkerStatus("Queued in WorkManager")
            val constraints = Constraints.Builder()
                .setRequiredNetworkType(NetworkType.CONNECTED)
                .build()

            val data = Data.Builder()
                .putString(KEY_EVENT_JSON, eventJson)
                .build()

            val request = OneTimeWorkRequestBuilder<EventDeliveryWorker>()
                .setConstraints(constraints)
                .setExpedited(OutOfQuotaPolicy.RUN_AS_NON_EXPEDITED_WORK_REQUEST)
                .setInputData(data)
                .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 15, TimeUnit.SECONDS)
                .build()

            WorkManager.getInstance(context).enqueueUniqueWork(
                "bridge_evt_$eventId",
                ExistingWorkPolicy.KEEP,
                request
            )
        }
    }
}
