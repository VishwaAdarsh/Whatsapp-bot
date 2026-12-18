package com.personalai.whatsappbridge.ui

import android.content.BroadcastReceiver
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.service.notification.NotificationListenerService
import android.widget.Button
import android.widget.EditText
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import androidx.appcompat.widget.SwitchCompat
import androidx.core.content.ContextCompat
import com.personalai.whatsappbridge.R
import com.personalai.whatsappbridge.config.BridgeConfig
import com.personalai.whatsappbridge.network.BridgeApiClient
import com.personalai.whatsappbridge.security.DeviceCredentialStore
import com.personalai.whatsappbridge.service.WhatsAppNotificationListenerService
import com.personalai.whatsappbridge.worker.EventDeliveryWorker
import java.util.concurrent.Executors

/**
 * Minimal companion setup & diagnostics UI.
 * Contains no AI chat interface; users continue using WhatsApp directly.
 */
class MainActivity : AppCompatActivity() {

    private lateinit var store: DeviceCredentialStore
    private val apiClient = BridgeApiClient()
    private val executor = Executors.newSingleThreadExecutor()

    private lateinit var txtListenerStatus: TextView
    private lateinit var txtPairingStatus: TextView
    private lateinit var txtDiagnostics: TextView
    private lateinit var edtBackendUrl: EditText
    private lateinit var edtPairingCode: EditText
    private lateinit var switchPauseBridge: SwitchCompat

    private val listenerReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) {
            refreshUiState()
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        store = DeviceCredentialStore(applicationContext)

        txtListenerStatus = findViewById(R.id.txtListenerStatus)
        txtPairingStatus = findViewById(R.id.txtPairingStatus)
        txtDiagnostics = findViewById(R.id.txtDiagnostics)
        edtBackendUrl = findViewById(R.id.edtBackendUrl)
        edtPairingCode = findViewById(R.id.edtPairingCode)
        switchPauseBridge = findViewById(R.id.switchPauseBridge)

        findViewById<Button>(R.id.btnOpenNotificationSettings).setOnClickListener {
            startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))
        }

        findViewById<Button>(R.id.btnOpenAppInfo).setOnClickListener {
            val intent = Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS).apply {
                data = Uri.fromParts("package", packageName, null)
            }
            startActivity(intent)
        }

        findViewById<Button>(R.id.btnBatterySettings).setOnClickListener {
            startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
        }

        findViewById<Button>(R.id.btnPairDevice).setOnClickListener {
            performPairing()
        }

        findViewById<Button>(R.id.btnVerifyConnection).setOnClickListener {
            verifyConnection()
        }

        switchPauseBridge.setOnCheckedChangeListener { _, isChecked ->
            store.setPaused(isChecked)
            val creds = store.loadCredentials()
            if (creds != null) {
                executor.execute {
                    val res = apiClient.setPaused(creds, isChecked)
                    runOnUiThread {
                        txtDiagnostics.text = if (res.ok) {
                            "Bridge pause state synced: $isChecked"
                        } else {
                            "Local pause set ($isChecked); backend sync failed: ${res.error}"
                        }
                    }
                }
            } else {
                txtDiagnostics.text = "Local pause set: $isChecked"
            }
        }

        refreshUiState()
    }

    override fun onResume() {
        super.onResume()
        ContextCompat.registerReceiver(
            this,
            listenerReceiver,
            IntentFilter(BridgeConfig.ACTION_LISTENER_STATE_CHANGED),
            ContextCompat.RECEIVER_NOT_EXPORTED
        )
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N &&
            isNotificationServiceEnabled() &&
            !WhatsAppNotificationListenerService.listenerConnectedState
        ) {
            try {
                NotificationListenerService.requestRebind(
                    ComponentName(this, WhatsAppNotificationListenerService::class.java)
                )
            } catch (_: Throwable) {
                // Ignore if OS restricts rebind
            }
        }
        refreshUiState()
    }

    override fun onPause() {
        unregisterReceiver(listenerReceiver)
        super.onPause()
    }

    private fun refreshUiState() {
        val enabled = isNotificationServiceEnabled()
        val connected = WhatsAppNotificationListenerService.listenerConnectedState
        txtListenerStatus.text = when {
            enabled && connected -> "Notification Access: Enabled & Connected"
            enabled -> "Notification Access: Enabled (Awaiting OS bind)"
            else -> "Notification Access: Disabled"
        }

        val creds = store.loadCredentials()
        if (creds != null) {
            edtBackendUrl.setText(creds.baseUrl)
            txtPairingStatus.text = "Device paired: ${creds.deviceId}"
        } else {
            txtPairingStatus.text = "Device: Not paired"
        }

        switchPauseBridge.isChecked = store.isPaused()
        txtDiagnostics.text = "OS: Android ${Build.VERSION.RELEASE} (SDK ${Build.VERSION.SDK_INT})\n${EventDeliveryWorker.lastActivitySummary}"
    }

    private fun performPairing() {
        val url = edtBackendUrl.text.toString().trim()
        val code = edtPairingCode.text.toString().trim()
        if (!BridgeConfig.isValidHttpsUrl(url)) {
            txtDiagnostics.text = "Error: Backend URL must start with https://"
            return
        }
        if (code.length < 6) {
            txtDiagnostics.text = "Error: Enter a valid pairing code."
            return
        }

        txtDiagnostics.text = "Pairing device..."
        executor.execute {
            val result = apiClient.pairDevice(
                baseUrl = url,
                pairingCode = code,
                deviceName = "${Build.MANUFACTURER} ${Build.MODEL}",
                osVersion = "Android ${Build.VERSION.RELEASE} (SDK ${Build.VERSION.SDK_INT})",
                appVersion = "0.1.0"
            )
            runOnUiThread {
                val creds = result.data
                if (result.ok && creds != null) {
                    store.saveCredentials(creds)
                    edtPairingCode.setText("")
                    refreshUiState()
                    txtDiagnostics.text = "Paired successfully. Credentials stored in Android Keystore."
                } else {
                    txtDiagnostics.text = "Pairing failed: ${result.error}"
                }
            }
        }
    }

    private fun verifyConnection() {
        val creds = store.loadCredentials()
        if (creds == null) {
            txtDiagnostics.text = "Error: Pair device first."
            return
        }
        txtDiagnostics.text = "Checking backend connection..."
        executor.execute {
            val res = apiClient.getStatus(creds)
            runOnUiThread {
                txtDiagnostics.text = if (res.ok) {
                    "Backend connected. Active=${res.data?.optBoolean("is_active")}, Paused=${res.data?.optBoolean("is_paused")}"
                } else {
                    "Connection check failed: ${res.error}"
                }
            }
        }
    }

    private fun isNotificationServiceEnabled(): Boolean {
        val flat = Settings.Secure.getString(contentResolver, "enabled_notification_listeners") ?: return false
        val target = ComponentName(this, WhatsAppNotificationListenerService::class.java).flattenToString()
        return flat.split(":").any { it.equals(target, ignoreCase = true) }
    }
}
