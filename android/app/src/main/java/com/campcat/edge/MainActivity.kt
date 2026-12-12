package com.campcat.edge

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.media.projection.MediaProjectionConfig
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.text.InputType
import android.view.View
import android.view.WindowInsets
import android.widget.AdapterView
import android.widget.ArrayAdapter
import android.widget.Button
import android.widget.EditText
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
    private var captureTarget: String? = null
    private val connectionChanged = { refreshControls() }

    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        captureTarget = state?.getString("captureTarget")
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
            text = "打开悬浮窗后，直接发送「打开战报」等请求。CampCat 会从当前页面导航。"
        })
        start = Button(this).apply {
            text = "打开悬浮窗并授权屏幕采集"
            setOnClickListener { requestCapture() }
        }
        content.addView(start)
        status = TextView(this).apply {
            accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE
            text = if (packAvailable) "" else "此安装包未附带个人战报技能包"
        }
        content.addView(status)
        if (BuildConfig.HAS_LOCAL_MODEL) {
            content.addView(TextView(this).apply { text = "对话选技能的模型" })
            content.addView(Spinner(this).apply {
                adapter = ArrayAdapter(
                    this@MainActivity, android.R.layout.simple_spinner_dropdown_item,
                    listOf("端侧 Qwen3-1.7B", "云端模型"),
                )
                setSelection(if (SkillModelSettings.useLocal(this@MainActivity)) 0 else 1)
                onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
                    override fun onItemSelected(parent: AdapterView<*>?, view: View?, position: Int, id: Long) {
                        SkillModelSettings.save(this@MainActivity, local = position == 0)
                    }
                    override fun onNothingSelected(parent: AdapterView<*>?) = Unit
                }
            })
        }
        content.addView(Button(this).apply {
            text = "云端模型设置"
            setOnClickListener { editCloudModel() }
        })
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

    @Suppress("DEPRECATION")
    private fun requestCapture() {
        val target = choices.getOrNull(targets.selectedItemPosition - 1) ?: return
        if (ProjectionCaptureService.current != null) {
            launch(target)
            return
        }
        val manager = getSystemService(MediaProjectionManager::class.java)
        captureTarget = target.packageName
        val consent = if (Build.VERSION.SDK_INT >= 34) {
            manager.createScreenCaptureIntent(MediaProjectionConfig.createConfigForDefaultDisplay())
        } else manager.createScreenCaptureIntent()
        startActivityForResult(consent, CAPTURE_REQUEST)
    }

    override fun onSaveInstanceState(outState: Bundle) {
        outState.putString("captureTarget", captureTarget)
        super.onSaveInstanceState(outState)
    }

    @Deprecated("Platform activity result callback")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode != CAPTURE_REQUEST) return
        val target = choices.firstOrNull { it.packageName == captureTarget }
        captureTarget = null
        if (resultCode != RESULT_OK || data == null || target == null) {
            status.text = "请授权屏幕采集后再打开悬浮窗。"
            return
        }
        try {
            val intent = Intent(this, ProjectionCaptureService::class.java).putExtra("consent", data)
            startForegroundService(intent)
            if (!launch(target)) stopService(intent)
        } catch (_: RuntimeException) {
            status.text = "无法启动屏幕采集，请重试。"
        }
    }

    private fun launch(target: Target): Boolean {
        val service = CampCatAccessibilityService.current
        if (service == null) {
            status.text = "请先在系统设置中启用 CampCat 无障碍服务。"
            refreshControls()
            return false
        }
        if (!service.showControls(target.packageName, useProjection = true)) {
            status.text = "技能正在停止，请稍后重试。"
            return false
        }
        getPreferences(MODE_PRIVATE).edit().putString("target", target.packageName).apply()
        try {
            startActivity(target.launchIntent)
            status.text = ""
            return true
        } catch (_: RuntimeException) {
            service.closeControls()
            status.text = "无法打开所选应用。"
            return false
        }
    }

    private fun refreshControls() {
        val ready = CampCatAccessibilityService.current != null
        permission.text = if (ready) "无障碍服务已开启" else "请开启 CampCat 无障碍服务"
        start.isEnabled = ready && packAvailable && targets.selectedItemPosition > 0
    }

    private fun editCloudModel() {
        val existing = CloudConfig.load(this)
        val fields = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), 0, dp(20), 0)
        }
        fun field(label: String, value: String, type: Int): EditText {
            fields.addView(TextView(this).apply { text = label })
            return EditText(this).apply {
                inputType = type
                setSingleLine(true)
                setText(value)
                fields.addView(this)
            }
        }
        val address = field("OpenAI 兼容 API 地址", existing?.baseUrl.orEmpty(),
            InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI)
        val model = field("模型名称", existing?.model.orEmpty(), InputType.TYPE_CLASS_TEXT)
        val key = field("API 密钥", "", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD)
        if (existing != null) key.hint = "留空保留现有密钥"
        val dialog = AlertDialog.Builder(this)
            .setTitle("云端模型设置")
            .setMessage("云端接收对话文本、相关页面与路径说明及候选技能摘要，用于选包。")
            .setView(ScrollView(this).apply { addView(fields) })
            .setNegativeButton("取消", null)
            .setPositiveButton("保存", null)
            .create()
        dialog.setOnShowListener {
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                val nextAddress = address.text.toString().trim()
                // A key belongs to its configured endpoint. Changing endpoints needs a fresh key.
                val retained = existing?.takeIf { it.baseUrl == nextAddress }?.apiKey.orEmpty()
                try {
                    CloudConfig.save(this, CloudConfig(
                        nextAddress, model.text.toString().trim(),
                        key.text.toString().trim().ifEmpty { retained },
                    ))
                    status.text = "云端模型配置已保存"
                    dialog.dismiss()
                } catch (_: Exception) {
                    address.error = "请填写有效的 HTTPS API 地址、模型和密钥。"
                }
            }
        }
        dialog.show()
    }

    private fun dp(size: Int) = (resources.displayMetrics.density * size).toInt()

    private companion object {
        const val CAPTURE_REQUEST = 1
    }
}
