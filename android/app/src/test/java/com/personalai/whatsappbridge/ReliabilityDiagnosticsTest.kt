package com.personalai.whatsappbridge

import com.personalai.whatsappbridge.diagnostics.BridgeDiagnosticsFormatter
import com.personalai.whatsappbridge.diagnostics.DiagnosticsSnapshot
import com.personalai.whatsappbridge.diagnostics.SubmittedEventRing
import com.personalai.whatsappbridge.model.ReplyActionMetadata
import com.personalai.whatsappbridge.network.ApiResult
import com.personalai.whatsappbridge.parser.RawNotificationSnapshot
import com.personalai.whatsappbridge.parser.WhatsAppNotificationParser
import com.personalai.whatsappbridge.reply.LastSentReply
import com.personalai.whatsappbridge.reply.ReplyActionTargetRegistry
import com.personalai.whatsappbridge.reply.ReplyCacheLogic
import com.personalai.whatsappbridge.worker.DeliveryOutcome
import com.personalai.whatsappbridge.worker.EventDeliveryEvaluator
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.ZoneId

class ReliabilityDiagnosticsTest {

    @Test
    fun `detects missing action, missing PendingIntent, non-free-form input, and valid free-form action`() {
        assertFalse(WhatsAppNotificationParser.hasUsableReplyAction(emptyList()))

        val noFreeForm = listOf(
            ReplyActionMetadata("action_0", "Mark Read", supportsFreeForm = false, hasPendingIntent = true)
        )
        assertFalse(WhatsAppNotificationParser.hasUsableReplyAction(noFreeForm))

        val noIntent = listOf(
            ReplyActionMetadata("action_0", "Reply", supportsFreeForm = true, hasPendingIntent = false)
        )
        assertFalse(WhatsAppNotificationParser.hasUsableReplyAction(noIntent))

        val usable = listOf(
            ReplyActionMetadata("action_0", "Mark Read", supportsFreeForm = false, hasPendingIntent = true),
            ReplyActionMetadata("action_1", "Reply", supportsFreeForm = true, hasPendingIntent = true)
        )
        assertTrue(WhatsAppNotificationParser.hasUsableReplyAction(usable))

        val snapshot = RawNotificationSnapshot(
            packageName = "com.whatsapp",
            notificationKey = "0|wa|1",
            postTimeMs = 1700000000000L,
            isGroupSummary = false,
            title = "Adarsh",
            text = "Hello",
            conversationTitle = "Adarsh",
            isGroupConversation = false,
            latestSenderName = "Adarsh",
            latestMessageText = "Hello",
            replyActions = noIntent
        )
        val evt = WhatsAppNotificationParser.parseSnapshot(snapshot, "dev-1")!!
        assertEquals("0", evt.metadata["usable_reply_actions"])
        assertTrue(evt.traceId.startsWith("tr-"))
        assertNotEquals("", evt.toJson().optString("trace_id"))
    }

    @Test
    fun `cache expiry and notification replacement eviction handle stale removals safely`() {
        val t0 = 1_000_000L
        assertFalse(ReplyCacheLogic.isExpired(cachedAtMs = t0, nowMs = t0 + 60_000L, ttlMs = 900_000L))
        assertTrue(ReplyCacheLogic.isExpired(cachedAtMs = t0, nowMs = t0 + 900_001L, ttlMs = 900_000L))

        // Replacement guard: newer postTime=2000 must NOT be wiped by delayed onNotificationRemoved(postTime=1000)
        assertFalse(
            ReplyCacheLogic.shouldEvictOnRemoval(
                cachedNotificationKey = "0|com.whatsapp|chat1",
                cachedPostTimeMs = 2000L,
                removedNotificationKey = "0|com.whatsapp|chat1",
                removedPostTimeMs = 1000L
            )
        )
        // Dismissal with postTime >= cachedPostTime DOES evict
        assertTrue(
            ReplyCacheLogic.shouldEvictOnRemoval(
                cachedNotificationKey = "0|com.whatsapp|chat1",
                cachedPostTimeMs = 2000L,
                removedNotificationKey = "0|com.whatsapp|chat1",
                removedPostTimeMs = 2000L
            )
        )
    }

    @Test
    fun `echo suppression blocks exact echoes and blank transient updates without dropping rapid distinct messages`() {
        val sent = LastSentReply("Hi, I am Kaju!", sentAtMs = 10_000L)
        // Distinct user follow-up within 1.5s MUST NOT be suppressed
        assertFalse(ReplyCacheLogic.shouldSuppressEcho(sent, "How are you?", nowMs = 11_500L))
        // Empty transient update within 3s burst IS suppressed
        assertTrue(ReplyCacheLogic.shouldSuppressEcho(sent, "", nowMs = 12_000L))
        // Exact self-echo within 60s IS suppressed
        assertTrue(ReplyCacheLogic.shouldSuppressEcho(sent, "Hi, I am Kaju!", nowMs = 12_000L))
        assertTrue(ReplyCacheLogic.shouldSuppressEcho(sent, "Hi, I am Kaju!", nowMs = 25_000L))
        assertFalse(ReplyCacheLogic.shouldSuppressEcho(sent, "Another question", nowMs = 25_000L))
        assertFalse(ReplyCacheLogic.shouldSuppressEcho(sent, "Hi, I am Kaju!", nowMs = 75_000L)) // past 60s
    }

    @Test
    fun `event-correlated target registry prevents replacement race and falls back to freshest valid action`() {
        val registry = ReplyActionTargetRegistry<String>(ttlMs = 900_000L)
        // Multiple rapid notifications in same conversation preserve distinct event targets
        registry.cacheTarget(
            eventId = "evt-1",
            conversationIdentifier = "Adarsh",
            notificationKey = "0|wa|adarsh",
            postTimeMs = 1_000L,
            payload = "intent_1",
            nowMs = 1_000L
        )
        registry.cacheTarget(
            eventId = "evt-2",
            conversationIdentifier = "Adarsh",
            notificationKey = "0|wa|adarsh",
            postTimeMs = 2_000L,
            payload = "intent_2",
            nowMs = 2_000L
        )
        // Separate conversation remains isolated
        registry.cacheTarget(
            eventId = "evt-other",
            conversationIdentifier = "Karan",
            notificationKey = "0|wa|karan",
            postTimeMs = 2_500L,
            payload = "intent_karan",
            nowMs = 2_500L
        )

        // Dispatching evt-1 selects intent_1 first, keeping intent_2 as freshest valid fallback
        val (forEvt1, state1) = registry.selectCandidates("Adarsh", eventId = "evt-1", nowMs = 3_000L)
        assertEquals("AVAILABLE", state1)
        assertEquals(listOf("intent_1", "intent_2"), forEvt1.map { it.payload })

        // Delayed removal of postTime=1_000L must only remove intent_1, leaving freshest intent_2 usable!
        registry.removeByNotificationKey("0|wa|adarsh", postTimeMs = 1_000L)
        val (fallbackForEvt1, stateFallback) = registry.selectCandidates("Adarsh", eventId = "evt-1", nowMs = 3_500L)
        assertEquals("AVAILABLE", stateFallback)
        assertEquals(listOf("intent_2"), fallbackForEvt1.map { it.payload })

        // Different conversation unaffected
        val (forKaran, stateKaran) = registry.selectCandidates("Karan", eventId = "evt-other", nowMs = 3_500L)
        assertEquals("AVAILABLE", stateKaran)
        assertEquals(listOf("intent_karan"), forKaran.map { it.payload })

        // Past TTL reports EXPIRED cleanly
        val (expiredCandidates, expiredState) = registry.selectCandidates("Adarsh", eventId = "evt-2", nowMs = 950_000L)
        assertTrue(expiredCandidates.isEmpty())
        assertEquals("EXPIRED", expiredState)
    }

    @Test
    fun `evaluates network error, http 429, http 5xx reason code, no-reply skip, and reply queued decisions`() {
        // Network failure -> RETRY
        val netErr = EventDeliveryEvaluator.evaluateResponse(ApiResult(ok = false, code = 0, error = "Network error"))
        assertEquals(DeliveryOutcome.RETRY, netErr.outcome)
        assertFalse(netErr.backendReachable)

        // HTTP 504 with structured AI_PROVIDER_TIMEOUT -> RETRY + exact reasonCode
        val timeoutJson = JSONObject(
            """{"status":"failed","trace_id":"tr-to-1","reply_decision":{"status":"failed","reason_code":"AI_PROVIDER_TIMEOUT"}}"""
        )
        val err504 = EventDeliveryEvaluator.evaluateResponse(ApiResult(ok = false, code = 504, data = timeoutJson, error = "Timed out"))
        assertEquals(DeliveryOutcome.RETRY, err504.outcome)
        assertEquals("AI_PROVIDER_TIMEOUT", err504.reasonCode)
        assertEquals("tr-to-1", err504.traceId)

        // HTTP 429 -> RETRY
        val err429 = EventDeliveryEvaluator.evaluateResponse(ApiResult(ok = false, code = 429, error = "HTTP 429"))
        assertEquals(DeliveryOutcome.RETRY, err429.outcome)

        // Backend no-reply decision -> DONE + CONTACT_AUTO_REPLY_DISABLED
        val skipJson = JSONObject(
            """{"status":"processed","trace_id":"tr-skip-1","reply_decision":{"status":"skipped","reason_code":"CONTACT_AUTO_REPLY_DISABLED"},"pending_reply_id":null}"""
        )
        val skipAck = EventDeliveryEvaluator.evaluateResponse(ApiResult(ok = true, code = 200, data = skipJson))
        assertEquals(DeliveryOutcome.DONE, skipAck.outcome)
        assertEquals("SKIPPED", skipAck.decisionStatus)
        assertEquals("CONTACT_AUTO_REPLY_DISABLED", skipAck.reasonCode)
        assertEquals("", skipAck.replyId)

        // Backend reply-queued decision -> DONE + REPLY_QUEUED
        val queueJson = JSONObject(
            """{"status":"processed","trace_id":"tr-q-1","reply_decision":{"status":"queued","reason_code":"REPLY_QUEUED"},"pending_reply_id":"rep-1","pending_reply_text":"Hi!","conversation_identifier":"Adarsh"}"""
        )
        val qAck = EventDeliveryEvaluator.evaluateResponse(ApiResult(ok = true, code = 200, data = queueJson))
        assertEquals(DeliveryOutcome.DONE, qAck.outcome)
        assertEquals("QUEUED", qAck.decisionStatus)
        assertEquals("REPLY_QUEUED", qAck.reasonCode)
        assertEquals("rep-1", qAck.replyId)
        assertEquals("Hi!", qAck.replyText)
        assertEquals("Adarsh", qAck.conversationId)
    }

    @Test
    fun `worker bounded retries stop after max attempts and diagnostics formatter renders full state`() {
        val (out1, lbl1) = EventDeliveryEvaluator.classifyAttempt(DeliveryOutcome.RETRY, runAttemptCount = 0, maxAttempts = 5)
        assertEquals(DeliveryOutcome.RETRY, out1)
        assertTrue(lbl1.contains("RETRY_SCHEDULED"))

        val (outMax, lblMax) = EventDeliveryEvaluator.classifyAttempt(DeliveryOutcome.RETRY, runAttemptCount = 4, maxAttempts = 5)
        assertEquals(DeliveryOutcome.FAILED, outMax)
        assertTrue(lblMax.contains("FAILED_MAX_ATTEMPTS"))

        val formatted = BridgeDiagnosticsFormatter.formatSnapshot(
            DiagnosticsSnapshot(
                listenerConnected = true,
                listenerChangedAtMs = 1700000000000L,
                devicePaired = true,
                backendReachable = true,
                databaseStatus = "Connected",
                lastNotificationAtMs = 1700000005000L,
                lastEventDeliveryAtMs = 1700000006000L,
                lastEventHttpCode = 200,
                lastTraceId = "tr-123456",
                lastEventDecision = "SKIPPED",
                skipOrFailureReason = "CONTACT_AUTO_REPLY_DISABLED",
                lastReplyAttemptAtMs = 0L,
                replyActionState = "AVAILABLE",
                workerStatus = "Direct delivery OK",
                lastSuccessfulReplyAtMs = 0L
            ),
            zoneId = ZoneId.of("Asia/Kolkata")
        )
        assertNotNull(formatted)
        assertTrue(formatted.contains("Listener: Connected"))
        assertTrue(formatted.contains("Database: Connected"))
        assertTrue(formatted.contains("Skip reason: CONTACT_AUTO_REPLY_DISABLED"))
        assertTrue(formatted.contains("Trace: tr-123456"))
        assertTrue(formatted.contains("Reply action: AVAILABLE"))
        assertTrue(formatted.contains("IST"))
    }

    @Test
    fun `bounded event ring evicts oldest after 64 entries and expires stale pending replies after 15m`() {
        var ring = ""
        for (i in 1..65) {
            ring = SubmittedEventRing.append(ring, "evt-$i")
        }
        assertFalse(SubmittedEventRing.contains(ring, "evt-1"))
        assertTrue(SubmittedEventRing.contains(ring, "evt-2"))
        assertTrue(SubmittedEventRing.contains(ring, "evt-65"))

        val beforeCount = ring.lineSequence().filter { it.isNotBlank() }.count()
        assertEquals(SubmittedEventRing.MAX_ENTRIES, beforeCount)
        ring = SubmittedEventRing.append(ring, "evt-65")
        assertEquals(beforeCount, ring.lineSequence().filter { it.isNotBlank() }.count())

        val nowMs = java.time.OffsetDateTime.parse("2026-12-19T12:30:00Z").toInstant().toEpochMilli()
        assertTrue(EventDeliveryEvaluator.isPendingReplyStale("2026-12-19T12:10:00Z", nowMs = nowMs))
        assertTrue(EventDeliveryEvaluator.isPendingReplyStale("2026-12-19T12:10:00", nowMs = nowMs))
        assertFalse(EventDeliveryEvaluator.isPendingReplyStale("2026-12-19T12:25:00+00:00", nowMs = nowMs))
        assertFalse(EventDeliveryEvaluator.isPendingReplyStale("not-a-timestamp", nowMs = nowMs))
    }
}
