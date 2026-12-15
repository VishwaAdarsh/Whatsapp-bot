package com.personalai.whatsappbridge.ui

import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import com.personalai.whatsappbridge.network.BridgeApiClient
import com.personalai.whatsappbridge.security.DeviceCredentialStore
import java.util.concurrent.Executors

/**
 * Phase 4.1 PoC: Receives user-shared WhatsApp voice notes via Android Share Sheet (ACTION_SEND).
 * Uses temporary FLAG_GRANT_READ_URI_PERMISSION; requires no storage/media permissions.
 */
class VoiceShareActivity : AppCompatActivity() {

    private val executor = Executors.newSingleThreadExecutor()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val statusView = TextView(this).apply {
            setPadding(48, 64, 48, 48)
            textSize = 16f
            text = "Preparing shared voice note..."
        }
        setContentView(statusView)

        if (intent?.action != Intent.ACTION_SEND) {
            statusView.text = "Unsupported action."
            return
        }

        val uri: Uri? = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            intent.getParcelableExtra(Intent.EXTRA_STREAM, Uri::class.java)
        } else {
            @Suppress("DEPRECATION")
            intent.getParcelableExtra(Intent.EXTRA_STREAM)
        }
        if (uri == null) {
            statusView.text = "No audio URI provided."
            return
        }

        val store = DeviceCredentialStore(applicationContext)
        val creds = store.loadCredentials()
        if (creds == null) {
            statusView.text = "Device is not paired. Pair in WhatsApp Bridge first."
            return
        }

        val mimeType = contentResolver.getType(uri) ?: intent.type ?: "audio/ogg"
        executor.execute {
            val bytes = try {
                contentResolver.openInputStream(uri)?.use { it.readBytes() }
            } catch (_: Exception) {
                null
            }
            if (bytes == null || bytes.isEmpty()) {
                runOnUiThread { statusView.text = "Failed to read shared audio stream." }
                return@execute
            }

            val res = BridgeApiClient().uploadVoiceNote(
                creds = creds,
                filename = "shared_voice.ogg",
                mimeType = mimeType,
                audioBytes = bytes
            )
            runOnUiThread {
                statusView.text = if (res.ok) {
                    val transcript = res.data?.optString("transcript").orEmpty()
                    val reply = res.data?.optString("agent_reply").orEmpty()
                    "Voice processed (${bytes.size} bytes).\nTranscript: $transcript\nReply: $reply"
                } else {
                    "Voice upload failed: ${res.error}"
                }
            }
        }
    }
}
