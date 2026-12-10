package com.campcat.edge

import android.content.Context

internal fun runReports(context: Context, session: DeviceSession): String {
    val library = SkillLibrary.install(context)
    val scale = session.templateScale(SkillLibrary.REFERENCE_WIDTH, SkillLibrary.REFERENCE_HEIGHT)
    val runtime = NativeRuntime(library, SkillLibrary.GRAPH, session, scale)
    val first = runtime.locate()
    val before = if (first.kind == LocateKind.UNKNOWN && !session.shouldStop()) runtime.locate() else first
    if (before.kind == LocateKind.ERROR) return before.message.ifEmpty { "无法定位当前页面" }
    if (before.kind != LocateKind.PAGE || before.anchor != SkillLibrary.START) {
        return "请回到游戏大地图（${before.anchor ?: kindLabel(before.kind)}）"
    }
    val result = runtime.runBundle(SkillLibrary.BUNDLE)
    if (!result.ok) return describeReportsFailure(result)
    if (result.finalLocation?.kind != LocateKind.PAGE || result.finalAnchor != SkillLibrary.END) {
        val location = result.finalAnchor ?: result.finalLocation?.let { kindLabel(it.kind) } ?: "未知"
        return "请检查战报页（当前 $location）"
    }
    return "已打开个人战报"
}

private fun describeReportsFailure(result: RunResult): String {
    if (result.errorCode == "not_found" && "reports_scroll_btn.png" in result.message) {
        val score = result.message.substringAfter(" (best=", "").substringBefore(' ')
        val threshold = result.message.substringAfter(" threshold=", "").substringBefore(')')
        val detail = if (score.isNotEmpty() && threshold.isNotEmpty()) "（$score/$threshold）" else ""
        return "卷轴按钮匹配失败$detail"
    }
    return result.message.ifEmpty { "技能未完成" }
}

private fun kindLabel(kind: LocateKind) = when (kind) {
    LocateKind.AMBIGUOUS -> "多个页面可能匹配"
    LocateKind.TRANSIENT -> "过渡页面"
    LocateKind.POPUP -> "弹窗"
    else -> "未知页面"
}
