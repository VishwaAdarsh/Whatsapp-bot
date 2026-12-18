package com.personalai.whatsappbridge.config

object BridgeConfig {
    val SUPPORTED_WHATSAPP_PACKAGES = setOf(
        "com.whatsapp",
        "com.whatsapp.w4b"
    )

    const val ACTION_LISTENER_STATE_CHANGED = "com.personalai.whatsappbridge.LISTENER_STATE"
    const val ACTION_DIAGNOSTICS_CHANGED = "com.personalai.whatsappbridge.DIAGNOSTICS_CHANGED"
    const val HTTP_TIMEOUT_SECONDS = 45L
    const val REPLY_CACHE_TTL_MS = 15 * 60 * 1000L
    const val MAX_DELIVERY_ATTEMPTS = 5

    fun isValidHttpsUrl(url: String): Boolean {
        val trimmed = url.trim().lowercase()
        return trimmed.startsWith("https://") && trimmed.length > "https://".length
    }
}
