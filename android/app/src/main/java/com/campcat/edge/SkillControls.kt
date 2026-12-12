package com.campcat.edge

import android.content.Context
import android.graphics.Color
import android.graphics.PixelFormat
import android.graphics.drawable.GradientDrawable
import android.text.TextUtils
import android.text.InputFilter
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.ViewConfiguration
import android.view.WindowInsets
import android.view.WindowManager
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputMethodManager
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import kotlin.math.abs

internal class SkillControls(
    context: Context,
    val target: String,
    private val onRun: () -> Unit,
    private val onSend: (String) -> Unit,
    private val onConfirm: (String) -> Unit,
    private val onStop: () -> Unit,
    onClose: () -> Unit,
) {
    private val manager = context.getSystemService(WindowManager::class.java)
    private val density = context.resources.displayMetrics.density
    private val params = WindowManager.LayoutParams(
        dp(280), WindowManager.LayoutParams.WRAP_CONTENT,
        WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY,
        WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL,
        PixelFormat.TRANSLUCENT,
    ).apply {
        gravity = Gravity.TOP or Gravity.LEFT
        title = "CampCat"
        setFitInsetsTypes(WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout())
        setFitInsetsIgnoringVisibility(true)
    }
    private var busy = false
    private var confirmation: String? = null
    private var positioned = false
    var editing = false
        private set
    private val keyboard = context.getSystemService(InputMethodManager::class.java)
    private val chat = ArrayDeque<ChatMessage>()
    private val transcript = TextView(context).apply {
        setTextColor(0xffdde7ec.toInt())
        maxLines = 3
        ellipsize = TextUtils.TruncateAt.END
        visibility = View.GONE
    }
    private val entry = EditText(context).apply {
        hint = "告诉 CampCat 要做什么"
        setTextColor(Color.WHITE)
        setHintTextColor(0xffb6c7ce.toInt())
        setSingleLine(true)
        filters = arrayOf(InputFilter.LengthFilter(800))
        imeOptions = EditorInfo.IME_ACTION_SEND or EditorInfo.IME_FLAG_NO_EXTRACT_UI
        setOnTouchListener { _, event ->
            if (!busy && event.actionMasked == MotionEvent.ACTION_DOWN) beginEdit()
            false
        }
        setOnEditorActionListener { _, id, _ ->
            if (id == EditorInfo.IME_ACTION_SEND) {
                send()
                true
            } else false
        }
    }
    private val sendButton = Button(context).apply {
        text = "发送"
        setOnClickListener { send() }
    }
    private val action = Button(context).apply {
        isAllCaps = false
        setOnClickListener {
            if (busy) onStop() else {
                endEdit()
                confirmation?.let(onConfirm) ?: onRun()
            }
        }
    }
    private val cancelConfirmation = Button(context).apply {
        text = "取消"
        visibility = View.GONE
        setOnClickListener { render("已取消。", false) }
    }
    private val status = TextView(context).apply {
        setTextColor(0xffdde7ec.toInt())
        textSize = 13f
        minLines = 2
        maxLines = 2
        ellipsize = TextUtils.TruncateAt.END
        accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE
    }
    private val panel = LinearLayout(context).apply {
        orientation = LinearLayout.VERTICAL
        setPadding(dp(10), dp(4), dp(10), dp(6))
        background = GradientDrawable().apply {
            setColor(0xff14252c.toInt())
            cornerRadius = dp(12).toFloat()
            setStroke(dp(1), 0xff47616c.toInt())
        }
        addView(LinearLayout(context).apply {
            gravity = Gravity.CENTER_VERTICAL
            addView(TextView(context).apply {
                text = "CampCat"
                setTextColor(Color.WHITE)
                textSize = 15f
                gravity = Gravity.CENTER_VERTICAL
                setOnTouchListener(dragListener(context))
            }, LinearLayout.LayoutParams(0, dp(44), 1f))
            addView(Button(context).apply {
                text = "关闭"
                setOnClickListener { onClose() }
            }, LinearLayout.LayoutParams(dp(66), dp(48)))
        })
        addView(transcript)
        addView(LinearLayout(context).apply {
            gravity = Gravity.CENTER_VERTICAL
            addView(entry, LinearLayout.LayoutParams(0, dp(48), 1f))
            addView(sendButton, LinearLayout.LayoutParams(dp(66), dp(48)))
        })
        addView(LinearLayout(context).apply {
            addView(action, LinearLayout.LayoutParams(0, dp(48), 1f))
            addView(cancelConfirmation, LinearLayout.LayoutParams(dp(66), dp(48)))
        })
        addView(status)
    }
    var attached = false
        private set

    init {
        render("发送请求后，CampCat 会从当前游戏页面导航。", false)
    }

    fun render(
        message: String, running: Boolean, stopping: Boolean = false, optionCount: Int = 0,
        confirmation: String? = null,
    ) {
        busy = running
        this.confirmation = confirmation.takeUnless { running }
        action.text = when {
            running -> "停止"
            this.confirmation != null -> "确认执行"
            else -> "运行个人战报"
        }
        cancelConfirmation.visibility = if (this.confirmation != null) View.VISIBLE else View.GONE
        action.isEnabled = !stopping
        entry.isEnabled = !running
        sendButton.isEnabled = !running
        val visibleLines = if (confirmation != null) 4 else if (optionCount == 0) 2 else optionCount + 3
        if (status.maxLines != visibleLines) {
            status.maxLines = visibleLines
            panel.post { if (attached) adjustPosition() }
        }
        status.text = message
    }

    fun show() {
        if (attached) return
        adjustPosition()
        manager.addView(panel, params)
        attached = true
    }

    fun hide() {
        if (!attached) return
        if (confirmation != null) render("已取消待确认的动作。", false)
        endEdit()
        manager.removeViewImmediate(panel)
        attached = false
    }

    fun adjustPosition() {
        val metrics = manager.currentWindowMetrics
        val insets = metrics.windowInsets.getInsetsIgnoringVisibility(params.fitInsetsTypes)
        val width = (metrics.bounds.width() - insets.left - insets.right).coerceAtLeast(1)
        val height = (metrics.bounds.height() - insets.top - insets.bottom).coerceAtLeast(1)
        params.width = minOf(dp(280), width)
        val maxX = width - params.width
        val maxY = (height - panel.height.coerceAtLeast(dp(150))).coerceAtLeast(0)
        if (!positioned) {
            params.x = (maxX - dp(12)).coerceAtLeast(0)
            params.y = maxY / 2
            positioned = true
        }
        params.x = params.x.coerceIn(0, maxX)
        params.y = params.y.coerceIn(0, maxY)
        if (attached) manager.updateViewLayout(panel, params)
    }

    @Suppress("DEPRECATION")
    fun windowId(): Int {
        if (!attached || !panel.isAttachedToWindow) return -1
        val node = panel.createAccessibilityNodeInfo()
        return try {
            node.windowId
        } finally {
            node.recycle()
        }
    }

    fun bounds(display: DisplayGeometry): WindowBounds? {
        if (!attached || !panel.isLaidOut || panel.display?.displayId != display.id) return null
        val origin = IntArray(2)
        panel.getLocationOnScreen(origin)
        return WindowBounds(origin[0], origin[1], origin[0] + panel.width, origin[1] + panel.height)
            .takeIf { it.fits(display) }
    }

    fun history(): List<ChatMessage> = chat.toList()

    fun record(role: String, text: String, options: List<ConversationOption> = emptyList()) {
        if (chat.size == 6) chat.removeFirst()
        chat.addLast(ChatMessage(role, text, options))
        transcript.text = chat.lastOrNull { it.role == "user" }?.text.orEmpty()
        transcript.visibility = if (transcript.text.isEmpty()) View.GONE else View.VISIBLE
    }

    private fun beginEdit() {
        if (editing || !attached) return
        editing = true
        params.flags = params.flags and WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE.inv()
        manager.updateViewLayout(panel, params)
        entry.requestFocus()
        entry.post { if (editing) keyboard.showSoftInput(entry, InputMethodManager.SHOW_IMPLICIT) }
    }

    private fun endEdit() {
        if (!editing) return
        editing = false
        keyboard.hideSoftInputFromWindow(entry.windowToken, 0)
        entry.clearFocus()
        params.flags = params.flags or WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE
        if (attached) manager.updateViewLayout(panel, params)
    }

    private fun send() {
        val text = entry.text.toString().trim()
        if (busy || text.isEmpty()) return
        entry.text.clear()
        endEdit()
        onSend(text)
    }

    private fun dragListener(context: Context): View.OnTouchListener {
        val slop = ViewConfiguration.get(context).scaledTouchSlop
        var downX = 0f
        var downY = 0f
        var startX = 0
        var startY = 0
        return View.OnTouchListener { _, event ->
            if (busy) return@OnTouchListener false
            when (event.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    downX = event.rawX
                    downY = event.rawY
                    startX = params.x
                    startY = params.y
                }
                MotionEvent.ACTION_MOVE -> {
                    val x = (event.rawX - downX).toInt()
                    val y = (event.rawY - downY).toInt()
                    if (abs(x) > slop || abs(y) > slop) {
                        params.x = startX + x
                        params.y = startY + y
                        adjustPosition()
                    }
                }
            }
            true
        }
    }

    private fun dp(value: Int) = (density * value + 0.5f).toInt()
}
