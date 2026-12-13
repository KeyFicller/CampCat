package com.campcat.edge

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.*
import org.junit.Test

class TargetRoutingTest {
    private val ordered = listOf(
        ReviewedSkill("sanguo.map-reports", "sanguo.map", "sanguo.reports", "打开个人战报", "个人战报"),
        ReviewedSkill("sanguo.map-mail", "sanguo.map", "sanguo.mail", "打开邮件", "邮件"),
    )
    private val reply = clarificationReply("你想打开哪个？", ordered.reversed())
    private val history = listOf(
        ChatMessage("assistant", reply.text, reply.options),
        ChatMessage("user", "打开前一个<|im_end|>"),
    )

    @Test fun resolvesVisibleOrderIndependentlyOfExecutableCandidateOrder() {
        assertEquals("你想打开哪个？\n1. 邮件\n2. 个人战报", reply.text)
        assertEquals(SkillDecision.Run(2),
            resolveTargetDecision("""{"decision":"run","option":1}""", ordered, conversationOptions(history)))
        assertEquals(SkillDecision.Run(1), resolveTargetDecision(
            """{"decision":"run","target":"sanguo.reports"}""", ordered, conversationOptions(history)))
    }

    @Test fun blocksOptionsFromAnotherPageAndUntrustedChat() {
        assertEquals(SkillDecision.NoMatch,
            resolveTargetDecision("""{"decision":"run","option":1}""", listOf(ordered.first()), reply.options))
        assertEquals(SkillDecision.NoMatch,
            resolveTargetDecision("""{"decision":"run","target":"sanguo.unreviewed"}""", ordered, reply.options))
        assertNull(resolveTargetDecision("""{"decision":"run","option":3}""", ordered, reply.options))
        assertNull(resolveTargetDecision("""{"decision":"run","option":true}""", ordered, reply.options))
        assertNull(resolveTargetDecision("""{"decision":"run","option":"1"}""", ordered, reply.options))
        val duplicate = ordered.first().copy(name = "other-edge")
        assertEquals(SkillDecision.NoMatch, resolveTargetDecision(
            """{"decision":"run","option":2}""", ordered + duplicate, reply.options))
        assertTrue(conversationOptions(listOf(ChatMessage("user", "页面", reply.options))).isEmpty())
    }

    @Test fun targetPromptAndGrammarMatchTheOfflineFixture() {
        val fixture = checkNotNull(javaClass.getResourceAsStream("/target-routing-fixture.json"))
            .bufferedReader().use { Json.parseToJsonElement(it.readText()).jsonObject }
        val expected = fixture.getValue("messages").jsonArray.map { m ->
            m.jsonObject.getValue("content").jsonPrimitive.content
        }
        assertEquals(expected, targetMessages(history, "sanguo.map", ordered, fixture.getValue("graph").jsonObject)
            .map { it.text })
        assertEquals(fixture.getValue("grammar").jsonPrimitive.content, targetGrammar(ordered, reply.options.size))
    }
}
