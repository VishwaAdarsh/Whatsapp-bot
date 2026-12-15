package com.personalai.whatsappbridge.parser

import com.personalai.whatsappbridge.config.BridgeConfig
import com.personalai.whatsappbridge.model.ReplyActionMetadata
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class WhatsAppNotificationParserTest {

    @Test
    fun `ignores non-whatsapp packages`() {
        val snapshot = RawNotificationSnapshot(
            packageName = "com.google.android.gm",
            notificationKey = "0|gmail|1",
            postTimeMs = 1700000000000L,
            isGroupSummary = false,
            title = "Gmail",
            text = "Hello",
            conversationTitle = null,
            isGroupConversation = false,
            latestSenderName = null,
            latestMessageText = null,
            replyActions = emptyList()
        )
        assertNull(WhatsAppNotificationParser.parseSnapshot(snapshot, "dev-1"))
    }

    @Test
    fun `ignores group summary notifications`() {
        val snapshot = RawNotificationSnapshot(
            packageName = "com.whatsapp",
            notificationKey = "0|wa|summary",
            postTimeMs = 1700000000000L,
            isGroupSummary = true,
            title = "WhatsApp",
            text = "3 messages from 2 chats",
            conversationTitle = null,
            isGroupConversation = false,
            latestSenderName = null,
            latestMessageText = null,
            replyActions = emptyList()
        )
        assertNull(WhatsAppNotificationParser.parseSnapshot(snapshot, "dev-1"))
    }

    @Test
    fun `parses direct whatsapp message with reply action and stable id`() {
        val snapshot = RawNotificationSnapshot(
            packageName = "com.whatsapp",
            notificationKey = "0|com.whatsapp|123",
            postTimeMs = 1700000000000L,
            isGroupSummary = false,
            title = "Rahul",
            text = "Meeting at 5 PM",
            conversationTitle = "Rahul",
            isGroupConversation = false,
            latestSenderName = "Rahul",
            latestMessageText = "Meeting at 5 PM",
            replyActions = listOf(ReplyActionMetadata("action_0", "Reply", true))
        )
        val event1 = WhatsAppNotificationParser.parseSnapshot(snapshot, "dev-1")
        val event2 = WhatsAppNotificationParser.parseSnapshot(snapshot, "dev-1")

        assertNotNull(event1)
        assertEquals("Rahul", event1!!.senderDisplayName)
        assertEquals("Rahul", event1.conversationIdentifier)
        assertEquals("Meeting at 5 PM", event1.messageText)
        assertFalse(event1.isRedacted)
        assertFalse(event1.isGroup)
        assertEquals(1, event1.availableReplyActions.size)
        assertEquals(event1.eventId, event2!!.eventId)
    }

    @Test
    fun `parses group message preserving group conversation and sender`() {
        val snapshot = RawNotificationSnapshot(
            packageName = "com.whatsapp",
            notificationKey = "0|com.whatsapp|grp1",
            postTimeMs = 1700000000000L,
            isGroupSummary = false,
            title = "Family Group: Priya",
            text = "Dinner at 8?",
            conversationTitle = "Family Group",
            isGroupConversation = true,
            latestSenderName = "Priya",
            latestMessageText = "Dinner at 8?",
            replyActions = emptyList()
        )
        val event = WhatsAppNotificationParser.parseSnapshot(snapshot, "dev-1")
        assertNotNull(event)
        assertTrue(event!!.isGroup)
        assertEquals("Family Group", event.conversationIdentifier)
        assertEquals("Priya", event.senderDisplayName)
    }

    @Test
    fun `marks redacted or hidden notifications safely without inventing text`() {
        val snapshot = RawNotificationSnapshot(
            packageName = "com.whatsapp",
            notificationKey = "0|com.whatsapp|red1",
            postTimeMs = 1700000000000L,
            isGroupSummary = false,
            title = "WhatsApp",
            text = "New message",
            conversationTitle = null,
            isGroupConversation = false,
            latestSenderName = null,
            latestMessageText = null,
            replyActions = emptyList()
        )
        val event = WhatsAppNotificationParser.parseSnapshot(snapshot, "dev-1")
        assertNotNull(event)
        assertTrue(event!!.isRedacted)
        assertNull(event.messageText)
        assertEquals("true", event.metadata["redacted_or_empty"])
    }

    @Test
    fun `detects voice note placeholder without inventing audio content`() {
        val snapshot = RawNotificationSnapshot(
            packageName = "com.whatsapp",
            notificationKey = "0|com.whatsapp|voice1",
            postTimeMs = 1700000000000L,
            isGroupSummary = false,
            title = "Rahul",
            text = "Voice message (0:15)",
            conversationTitle = "Rahul",
            isGroupConversation = false,
            latestSenderName = "Rahul",
            latestMessageText = "Voice message (0:15)",
            replyActions = emptyList()
        )
        val event = WhatsAppNotificationParser.parseSnapshot(snapshot, "dev-1")
        assertNotNull(event)
        assertEquals("true", event!!.metadata["voice_note_detected"])
    }

    @Test
    fun `ignores self echo notifications from You`() {
        val snapshot = RawNotificationSnapshot(
            packageName = "com.whatsapp",
            notificationKey = "0|com.whatsapp|self1",
            postTimeMs = 1700000000000L,
            isGroupSummary = false,
            title = "Adarsh",
            text = "You: Hello!",
            conversationTitle = "Adarsh",
            isGroupConversation = false,
            latestSenderName = "You",
            latestMessageText = "Hello!",
            replyActions = emptyList()
        )
        assertNull(WhatsAppNotificationParser.parseSnapshot(snapshot, "dev-1"))
    }

    @Test
    fun `validates https-only backend urls`() {
        assertTrue(BridgeConfig.isValidHttpsUrl("https://agent.example.com"))
        assertFalse(BridgeConfig.isValidHttpsUrl("http://agent.example.com"))
        assertFalse(BridgeConfig.isValidHttpsUrl("https://"))
    }
}
