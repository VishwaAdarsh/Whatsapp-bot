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
import com.personalai.whatsappbridge.model.DeviceCredentials
import com.personalai.whatsappbridge.network.BridgeApiClient
import com.personalai.whatsappbridge.reply.RemoteInputReplyExecutor
import com.personalai.whatsappbridge.security.DeviceCredentialStore
import java.util.concurrent.TimeUnit

/**
 * Persistent WorkManager delivery worker that retries temporary network failures
 * using exponential backoff and idempotent event_id keys.
 */
class EventDeliveryWorker(
    appContext: Context,
    params: WorkerParameters
) : Worker(appContext, params) {

    override fun doWork(): Result {
        val eventJson = inputData.getString(KEY_EVENT_JSON) ?: return Result.failure()
        val store = DeviceCredentialStore(applicationContext)
        if (store.isPaused()) {
            return Result.success()
        }
        val creds = store.loadCredentials() ?: return Result.retry()

        val outcome = deliverNow(applicationContext, creds, eventJson)
        return when (outcome) {
            DeliveryOutcome.DONE -> Result.success()
            DeliveryOutcome.RETRY -> Result.retry()
            DeliveryOutcome.FAILED -> Result.failure()
        }
    }

    enum class DeliveryOutcome { DONE, RETRY, FAILED }

    companion object {
        private const val KEY_EVENT_JSON = "event_json"

        @Volatile
        var lastActivitySummary: String = "No events processed in this session yet."
            private set

        private fun optNonNull(obj: org.json.JSONObject?, key: String): String {
            if (obj == null || obj.isNull(key)) return ""
            return obj.optString(key).orEmpty()
        }

        fun deliverNow(context: Context, creds: DeviceCredentials, eventJson: String): DeliveryOutcome {
            val client = BridgeApiClient()
            val response = client.sendEvent(creds, eventJson)
            if (response.ok) {
                val data = response.data
                val evtStatus = optNonNull(data, "status").ifEmpty { "ok" }
                val replyId = optNonNull(data, "pending_reply_id")
                val replyText = optNonNull(data, "pending_reply_text")
                val convId = optNonNull(data, "conversation_identifier")
                if (replyId.isNotEmpty() && replyText.isNotEmpty() && convId.isNotEmpty()) {
                    val dispatchStatus = executeAndReport(context, client, creds, replyId, convId, replyText)
                    lastActivitySummary = "Event: $evtStatus | Reply: $dispatchStatus"
                } else {
                    lastActivitySummary = "Event: $evtStatus | No auto-reply queued"
                }
                drainPendingReplies(context, client, creds, excludeReplyId = replyId)
                return DeliveryOutcome.DONE
            }
            lastActivitySummary = "Backend delivery failed (HTTP ${response.code}): ${response.error ?: "error"}"
            return if (response.code == 0 || response.code >= 500) {
                DeliveryOutcome.RETRY
            } else {
                DeliveryOutcome.FAILED
            }
        }

        private fun executeAndReport(
            context: Context,
            client: BridgeApiClient,
            creds: DeviceCredentials,
            replyId: String,
            convId: String,
            replyText: String
        ): String {
            val dispatch = RemoteInputReplyExecutor.executeReply(
                context = context,
                conversationIdentifier = convId,
                replyText = replyText
            )
            client.reportReplyOutcome(
                creds = creds,
                replyId = replyId,
                status = dispatch.status,
                failureReason = dispatch.failureReason
            )
            return dispatch.status
        }

        private fun drainPendingReplies(
            context: Context,
            client: BridgeApiClient,
            creds: DeviceCredentials,
            excludeReplyId: String
        ) {
            val pending = client.fetchPendingReplies(creds)
            val arr = pending.data ?: return
            for (i in 0 until arr.length()) {
                val item = arr.optJSONObject(i) ?: continue
                val rid = item.optString("reply_id").orEmpty()
                val conv = item.optString("conversation_identifier").orEmpty()
                val text = item.optString("reply_text").orEmpty()
                if (rid.isEmpty() || rid == excludeReplyId || conv.isEmpty() || text.isEmpty()) continue
                if (RemoteInputReplyExecutor.hasActiveReplyTarget(conv)) {
                    executeAndReport(context, client, creds, rid, conv, text)
                }
            }
        }

        fun enqueue(context: Context, eventId: String, eventJson: String) {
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
