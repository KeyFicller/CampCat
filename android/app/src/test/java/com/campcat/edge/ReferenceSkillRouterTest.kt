package com.campcat.edge

import java.io.File
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class ReferenceSkillRouterTest {
    @Test fun androidReferencePromptsMatchTheFrozenOfflinePipeline() {
        val fixture = System.getenv("CAMPCAT_REFERENCE_FIXTURE")?.let(::File) ?: return
        val graphFile = File(checkNotNull(System.getenv("CAMPCAT_REFERENCE_GRAPH")))
        val head = File(checkNotNull(System.getenv("CAMPCAT_REFERENCE_HEAD")))
        val graph = Json.parseToJsonElement(graphFile.readText()).jsonObject
        val skills = candidates(graph, graph, reviewedSkills)
        val router = ReferenceSkillRouter(head.readBytes(), BuildConfig.LOCAL_MODEL_SHA256)
        assertTrue(router.supports(skills))
        var count = 0
        fixture.forEachLine { line ->
            val row = Json.parseToJsonElement(line).jsonObject
            val history = row.getValue("history").jsonArray.map {
                val message = it.jsonObject
                ChatMessage(message.getValue("role").jsonPrimitive.content, message.getValue("text").jsonPrimitive.content)
            }
            val request = router.request(history, row.getValue("anchor").jsonPrimitive.content, skills, graph, reviewedNavigation)
            val id = row.getValue("id").jsonPrimitive.content
            assertEquals(id, row.getValue("prompts").jsonArray.map { it.jsonPrimitive.content }, request.prompts)
            assertEquals(id, row.getValue("navigationOnly").jsonPrimitive.boolean, request.navigationOnly)
            count++
        }
        assertEquals(170, count)
    }
}
