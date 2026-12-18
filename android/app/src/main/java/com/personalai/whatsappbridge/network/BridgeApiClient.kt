package com.personalai.whatsappbridge.network

import com.personalai.whatsappbridge.config.BridgeConfig
import com.personalai.whatsappbridge.model.DeviceCredentials
import com.personalai.whatsappbridge.model.NormalizedBridgeEvent
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.TimeUnit

data class ApiResult<T>(
    val ok: Boolean,
    val code: Int,
    val data: T? = null,
    val error: String? = null
)

class BridgeApiClient {
    private val client = OkHttpClient.Builder()
        .connectTimeout(BridgeConfig.HTTP_TIMEOUT_SECONDS, TimeUnit.SECONDS)
        .readTimeout(BridgeConfig.HTTP_TIMEOUT_SECONDS, TimeUnit.SECONDS)
        .writeTimeout(BridgeConfig.HTTP_TIMEOUT_SECONDS, TimeUnit.SECONDS)
        .build()

    private val jsonMediaType = "application/json; charset=utf-8".toMediaType()

    fun pairDevice(
        baseUrl: String,
        pairingCode: String,
        deviceName: String,
        osVersion: String,
        appVersion: String
    ): ApiResult<DeviceCredentials> {
        if (!BridgeConfig.isValidHttpsUrl(baseUrl)) {
            return ApiResult(false, 0, error = "HTTPS URL is required.")
        }
        val body = JSONObject().apply {
            put("pairing_code", pairingCode.trim())
            put("device_name", deviceName)
            put("platform", "android")
            put("os_version", osVersion)
            put("app_version", appVersion)
        }
        val req = Request.Builder()
            .url("${baseUrl.trimEnd('/')}/api/v1/bridge/pair")
            .post(body.toString().toRequestBody(jsonMediaType))
            .build()

        return try {
            client.newCall(req).execute().use { resp ->
                val raw = resp.body?.string().orEmpty()
                if (!resp.isSuccessful) {
                    return ApiResult(false, resp.code, error = "Pairing failed (${resp.code})")
                }
                val json = JSONObject(raw)
                ApiResult(
                    ok = true,
                    code = resp.code,
                    data = DeviceCredentials(
                        baseUrl = baseUrl.trimEnd('/'),
                        deviceId = json.getString("device_id"),
                        deviceToken = json.getString("device_token")
                    )
                )
            }
        } catch (exc: Exception) {
            ApiResult(false, 0, error = "Network error: ${exc.javaClass.simpleName}")
        }
    }

    fun getStatus(creds: DeviceCredentials): ApiResult<JSONObject> {
        val req = authenticatedRequest(creds, "/api/v1/bridge/status").get().build()
        return executeJson(req)
    }

    fun setPaused(creds: DeviceCredentials, paused: Boolean): ApiResult<JSONObject> {
        val body = JSONObject().apply { put("paused", paused) }
        val req = authenticatedRequest(creds, "/api/v1/bridge/pause")
            .post(body.toString().toRequestBody(jsonMediaType))
            .build()
        return executeJson(req)
    }

    fun sendEvent(creds: DeviceCredentials, eventJson: String): ApiResult<JSONObject> {
        val req = authenticatedRequest(creds, "/api/v1/bridge/events")
            .post(eventJson.toRequestBody(jsonMediaType))
            .build()
        return executeJson(req)
    }

    fun uploadVoiceNote(
        creds: DeviceCredentials,
        filename: String,
        mimeType: String,
        audioBytes: ByteArray
    ): ApiResult<JSONObject> {
        val fileBody = audioBytes.toRequestBody(mimeType.toMediaType())
        val multipart = MultipartBody.Builder()
            .setType(MultipartBody.FORM)
            .addFormDataPart("file", filename, fileBody)
            .build()
        val req = authenticatedRequest(creds, "/api/v1/bridge/voice")
            .post(multipart)
            .build()
        return executeJson(req)
    }

    fun reportReplyOutcome(
        creds: DeviceCredentials,
        replyId: String,
        status: String,
        failureReason: String?,
        traceId: String? = null
    ): ApiResult<JSONObject> {
        val body = JSONObject().apply {
            put("status", status)
            if (failureReason != null) put("failure_reason", failureReason)
            if (!traceId.isNullOrEmpty()) put("trace_id", traceId)
        }
        val req = authenticatedRequest(creds, "/api/v1/bridge/replies/$replyId/outcome")
            .post(body.toString().toRequestBody(jsonMediaType))
            .build()
        return executeJson(req)
    }

    fun fetchPendingReplies(creds: DeviceCredentials): ApiResult<JSONArray> {
        val req = authenticatedRequest(creds, "/api/v1/bridge/replies/pending").get().build()
        return try {
            client.newCall(req).execute().use { resp ->
                val raw = resp.body?.string().orEmpty()
                if (!resp.isSuccessful) {
                    return ApiResult(false, resp.code, error = "HTTP ${resp.code}")
                }
                ApiResult(true, resp.code, data = if (raw.isNotEmpty()) JSONArray(raw) else JSONArray())
            }
        } catch (exc: Exception) {
            ApiResult(false, 0, error = "Network error: ${exc.javaClass.simpleName}")
        }
    }

    private fun authenticatedRequest(creds: DeviceCredentials, path: String): Request.Builder {
        val tsSeconds = (System.currentTimeMillis() / 1000L).toString()
        return Request.Builder()
            .url("${creds.baseUrl.trimEnd('/')}$path")
            .header("X-Device-Id", creds.deviceId)
            .header("Authorization", "Bearer ${creds.deviceToken}")
            .header("X-Timestamp", tsSeconds)
    }

    private fun executeJson(req: Request): ApiResult<JSONObject> {
        return try {
            client.newCall(req).execute().use { resp ->
                val raw = resp.body?.string().orEmpty()
                val parsed = try {
                    if (raw.startsWith("{")) JSONObject(raw) else null
                } catch (_: Exception) {
                    null
                }
                if (!resp.isSuccessful) {
                    return ApiResult(
                        ok = false,
                        code = resp.code,
                        data = parsed,
                        error = parsed?.optString("detail")?.ifEmpty { "HTTP ${resp.code}" } ?: "HTTP ${resp.code}"
                    )
                }
                ApiResult(true, resp.code, data = parsed ?: JSONObject())
            }
        } catch (exc: Exception) {
            ApiResult(false, 0, error = "Network error: ${exc.javaClass.simpleName}")
        }
    }
}
