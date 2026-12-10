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

class MainActivity : Activity() {
    private data class Target(val label: String, val packageName: String, val launchIntent: Intent)

    private lateinit var permission: TextView
    private lateinit var targets: Spinner
    private lateinit var start: Button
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
        content.addView(TextView(this).apply {
            text = "打开悬浮窗后，在游戏大地图上按「运行个人战报」。"
        })
        start = Button(this).apply {
            text = "打开游戏悬浮窗"
            setOnClickListener { launch() }
        }
        content.addView(start)
        status = TextView(this).apply {
            accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE
            text = if (packAvailable) "" else "此安装包未附带个人战报技能包"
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
        if (!packAvailable) return
        val target = choices.getOrNull(targets.selectedItemPosition - 1) ?: return
        val service = CampCatAccessibilityService.current
        if (service == null) {
            status.text = "请先在系统设置中启用 CampCat 无障碍服务。"
            refreshControls()
            return
        }
        if (!service.showControls(target.packageName)) {
            status.text = "技能正在停止，请稍后重试。"
            return
        }
        getPreferences(MODE_PRIVATE).edit().putString("target", target.packageName).apply()
        try {
            startActivity(target.launchIntent)
            status.text = ""
        } catch (_: RuntimeException) {
            service.closeControls()
            status.text = "无法打开所选应用。"
        }
    }

    private fun refreshControls() {
        val ready = CampCatAccessibilityService.current != null
        permission.text = if (ready) "无障碍服务已开启" else "请开启 CampCat 无障碍服务"
        start.isEnabled = ready && packAvailable && targets.selectedItemPosition > 0
    }

    private fun dp(size: Int) = (resources.displayMetrics.density * size).toInt()
}
