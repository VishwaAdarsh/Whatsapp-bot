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

        val client = BridgeApiClient()
        val response = client.sendEvent(creds, eventJson)
        if (response.ok) {
            val data = response.data
            val replyId = data?.optString("pending_reply_id").orEmpty()
            val replyText = data?.optString("pending_reply_text").orEmpty()
            val convId = data?.optString("conversation_identifier").orEmpty()
            if (replyId.isNotEmpty() && replyText.isNotEmpty() && convId.isNotEmpty()) {
                val dispatch = RemoteInputReplyExecutor.executeReply(
                    context = applicationContext,
                    conversationIdentifier = convId,
                    replyText = replyText
                )
                client.reportReplyOutcome(
                    creds = creds,
                    replyId = replyId,
                    status = dispatch.status,
                    failureReason = dispatch.failureReason
                )
            }
            return Result.success()
        }
        // Retry on transient network errors (0) or server/5xx errors; fail on 4xx client/auth errors
        return if (response.code == 0 || response.code >= 500) {
            Result.retry()
        } else {
            Result.failure()
        }
    }

    companion object {
        private const val KEY_EVENT_JSON = "event_json"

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
