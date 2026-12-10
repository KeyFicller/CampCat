package com.campcat.edge

import android.app.Activity
import android.content.Intent
import android.os.Bundle
import android.provider.Settings
import android.view.View
import android.view.WindowInsets
import android.widget.AdapterView
import android.widget.ArrayAdapter
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.Spinner
import android.widget.TextView
import java.util.concurrent.Executors

class MainActivity : Activity() {
    private data class Target(val label: String, val packageName: String, val launchIntent: Intent)

    private val worker = Executors.newSingleThreadExecutor()
    private var run: DeviceSession? = null
    private lateinit var permission: TextView
    private lateinit var targets: Spinner
    private lateinit var start: Button
    private lateinit var stop: Button
    private lateinit var status: TextView
    private var packAvailable = false
    private var choices: List<Target> = emptyList()
    private val connectionChanged = { refreshControls() }

    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        packAvailable = SkillLibrary.isPackaged(this)
        setTitle("CampCat")
        val content = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
        }
        val scroll = ScrollView(this).apply {
            setOnApplyWindowInsetsListener { view, insets ->
                val bars = insets.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout())
                view.setPadding(bars.left + dp(20), bars.top + dp(20), bars.right + dp(20), bars.bottom + dp(20))
                insets
            }
            addView(content)
        }

        content.addView(TextView(this).apply { text = "CampCat"; textSize = 26f })
        permission = TextView(this)
        content.addView(permission)
        content.addView(Button(this).apply {
            text = "打开无障碍设置"
            setOnClickListener { startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)) }
        })

        choices = availableTargets()
        content.addView(TextView(this).apply { text = "目标应用" })
        targets = Spinner(this).apply {
            adapter = ArrayAdapter(
                this@MainActivity, android.R.layout.simple_spinner_dropdown_item,
                listOf("请选择应用") + choices.map { "${it.label} (${it.packageName})" },
            )
            val lastTarget = getPreferences(MODE_PRIVATE).getString("target", null)
            setSelection(choices.indexOfFirst { it.packageName == lastTarget } + 1)
        }
        content.addView(targets)
        content.addView(TextView(this).apply { text = "请先把目标应用停在游戏大地图。" })
        start = Button(this).apply {
            text = "运行个人战报技能"
            setOnClickListener { launch() }
        }
        content.addView(start)
        stop = Button(this).apply {
            text = "停止"
            setOnClickListener {
                run?.stop()
                status.text = "正在停止…"
            }
        }
        content.addView(stop)
        status = TextView(this).apply {
            accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE
            text = if (packAvailable) "等待运行" else "此安装包未附带个人战报技能包"
        }
        content.addView(status)
        setContentView(scroll)
        targets.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(parent: AdapterView<*>?, view: View?, position: Int, id: Long) =
                refreshControls()
            override fun onNothingSelected(parent: AdapterView<*>?) = refreshControls()
        }
        refreshControls()
    }

    override fun onStart() {
        super.onStart()
        CampCatAccessibilityService.addConnectionObserver(connectionChanged)
        refreshControls()
    }

    override fun onStop() {
        CampCatAccessibilityService.removeConnectionObserver(connectionChanged)
        super.onStop()
    }

    override fun onDestroy() {
        run?.stop()
        worker.shutdown()
        super.onDestroy()
    }

    @Suppress("DEPRECATION")
    private fun availableTargets(): List<Target> {
        val launcher = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
        return packageManager.queryIntentActivities(launcher, 0)
            .filter { it.activityInfo.packageName != packageName }
            .distinctBy { it.activityInfo.packageName }
            .mapNotNull {
                val info = it.activityInfo
                val intent = packageManager.getLaunchIntentForPackage(info.packageName)
                    ?: return@mapNotNull null
                val component = intent.component ?: return@mapNotNull null
                Target(it.loadLabel(packageManager).toString(), component.packageName, intent)
            }
            .sortedBy { it.label }
    }

    private fun launch() {
        if (run != null || !packAvailable) return
        val target = choices.getOrNull(targets.selectedItemPosition - 1) ?: return
        val service = CampCatAccessibilityService.current
        if (service == null) {
            status.text = "请先在系统设置中启用 CampCat 无障碍服务。"
            refreshControls()
            return
        }
        val session = service.openSession(target.packageName)
        if (session == null) {
            status.text = "当前已有运行中的技能。"
            return
        }
        run = session
        getPreferences(MODE_PRIVATE).edit().putString("target", target.packageName).apply()
        status.text = "正在等待目标应用进入前台…"
        refreshControls()
        try {
            startActivity(target.launchIntent)
        } catch (_: RuntimeException) {
            finishRun(service, session, "无法打开所选应用。")
            return
        }
        worker.execute {
            val result = try {
                if (session.awaitTarget(15_000)) runReports(session)
                else session.failure?.description ?: "目标应用不可用。"
            } catch (error: Exception) {
                error.message ?: "CampCat 运行失败。"
            }
            val gestures = session.completedGestures
            runOnUiThread { finishRun(service, session, "$result 已完成手势 $gestures 次。") }
        }
    }

    private fun runReports(session: DeviceSession): String {
        val library = SkillLibrary.install(applicationContext)
        val runtime = NativeRuntime(library, SkillLibrary.GRAPH, session)
        val before = runtime.locate()
        if (before.kind == LocateKind.ERROR) {
            return before.message.ifEmpty { "无法定位当前页面。" }
        }
        if (before.kind != LocateKind.PAGE || before.anchor != SkillLibrary.START) {
            return "请先回到游戏大地图。实际定位为 ${before.anchor ?: kindLabel(before.kind)}。"
        }
        val result = runtime.runBundle(SkillLibrary.BUNDLE)
        if (!result.ok) return "技能未完成。 ${result.message}"
        if (result.finalLocation?.kind != LocateKind.PAGE || result.finalAnchor != SkillLibrary.END) {
            val location = result.finalAnchor ?: result.finalLocation?.let { kindLabel(it.kind) } ?: "未知"
            return "脚本已执行。实际定位为 $location，请检查目标页面。"
        }
        return "已打开个人战报（${SkillLibrary.END}）。"
    }

    private fun finishRun(service: CampCatAccessibilityService, session: DeviceSession, message: String) {
        service.closeSession(session)
        if (run === session) run = null
        if (!isDestroyed) {
            status.text = message
            refreshControls()
        }
    }

    private fun refreshControls() {
        val ready = CampCatAccessibilityService.current != null
        permission.text = if (ready) "无障碍服务已开启" else "请开启 CampCat 无障碍服务"
        targets.isEnabled = run == null
        start.isEnabled = run == null && ready && packAvailable && targets.selectedItemPosition > 0
        stop.isEnabled = run != null
    }

    private fun kindLabel(kind: LocateKind) = when (kind) {
        LocateKind.AMBIGUOUS -> "多个页面可能匹配"
        LocateKind.TRANSIENT -> "过渡页面"
        LocateKind.POPUP -> "弹窗"
        else -> "未知页面"
    }

    private fun dp(size: Int) = (resources.displayMetrics.density * size).toInt()
}
