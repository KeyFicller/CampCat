package com.campcat.edge

import android.content.Context
import android.content.res.ColorStateList
import android.graphics.Color
import android.graphics.PixelFormat
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.RippleDrawable
import android.text.Editable
import android.text.InputFilter
import android.text.TextUtils
import android.text.TextWatcher
import android.util.TypedValue
import android.view.Gravity
import android.view.KeyEvent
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
import android.widget.ProgressBar
import android.widget.ScrollView
import android.widget.TextView
import kotlin.math.abs
import kotlin.math.roundToInt

internal class SkillControls(
    context: Context,
    val target: String,
    private val onSend: (String) -> Unit,
    private val onConfirm: (String) -> Unit,
    private val onStop: () -> Unit,
    onClose: () -> Unit,
) {
    private val manager = context.getSystemService(WindowManager::class.java)
    private val keyboard = context.getSystemService(InputMethodManager::class.java)
    private val density = context.resources.displayMetrics.density
    private val params = WindowManager.LayoutParams(
        dp(EXPANDED_WIDTH), WindowManager.LayoutParams.WRAP_CONTENT,
        WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY,
        WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL,
        PixelFormat.TRANSLUCENT,
    ).apply {
        gravity = Gravity.TOP or Gravity.LEFT
        title = "CampCat"
        softInputMode = WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE
        setFitInsetsTypes(WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout())
        setFitInsetsIgnoringVisibility(true)
    }
    private val chat = ArrayDeque<ChatMessage>()
    private var busy = false
    private var confirmation: String? = null
    private var collapsed = false
    private var positioned = false
    var editing = false
        private set
    var attached = false
        private set

    private val messages = column(context)
    private val transcript = ChatScroll(context).apply {
        scrollBarStyle = View.SCROLLBARS_INSIDE_OVERLAY
        overScrollMode = View.OVER_SCROLL_NEVER
        isFocusable = false
        addView(messages)
        visibility = View.GONE
    }
    private val entry = EditText(context).apply {
        hint = "输入请求"
        contentDescription = "输入请求"
        setTextColor(INK)
        setHintTextColor(MUTED)
        setTextSize(TypedValue.COMPLEX_UNIT_SP, 14f)
        background = surface(FIELD, 11, BORDER)
        setPadding(dp(11), 0, dp(8), 0)
        gravity = Gravity.CENTER_VERTICAL
        setSingleLine(true)
        filters = arrayOf(InputFilter.LengthFilter(800))
        imeOptions = EditorInfo.IME_ACTION_SEND or EditorInfo.IME_FLAG_NO_EXTRACT_UI
        setOnTouchListener { _, event ->
            if (!busy && event.actionMasked == MotionEvent.ACTION_DOWN) beginEdit()
            false
        }
        setOnEditorActionListener { _, id, event ->
            val enter = event?.keyCode == KeyEvent.KEYCODE_ENTER && event.action == KeyEvent.ACTION_DOWN
            if (id != EditorInfo.IME_ACTION_SEND && !enter) return@setOnEditorActionListener false
            send()
            true
        }
    }
    private val sendButton = control(context, "发送", ACCENT, ON_ACCENT, radius = 11).apply {
        setOnClickListener { send() }
    }
    private val fold = control(context, "−", CHIP, MUTED, radius = 9).apply {
        textSize = 20f
        contentDescription = "收起悬浮窗"
        setOnClickListener { toggleCollapsed() }
    }
    private val close = control(context, "×", CHIP, MUTED, radius = 9).apply {
        textSize = 20f
        contentDescription = "关闭"
        setOnClickListener { onClose() }
    }
    private val action = control(context, "", CHIP, INK).apply {
        setOnClickListener {
            if (busy) onStop() else confirmation?.let { skill ->
                endEdit()
                onConfirm(skill)
            }
        }
    }
    private val cancelConfirmation = control(context, "取消", CHIP, INK).apply {
        setOnClickListener { render("已取消。", running = false) }
    }
    private val progress = ProgressBar(context, null, android.R.attr.progressBarStyleSmall).apply {
        indeterminateTintList = ColorStateList.valueOf(ACCENT)
        importantForAccessibility = View.IMPORTANT_FOR_ACCESSIBILITY_NO
    }
    private val status = label(context, 12f, MUTED).apply {
        accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE
    }
    private val notice = ChatScroll(context).apply {
        heightLimit = dp(72)
        overScrollMode = View.OVER_SCROLL_NEVER
        isFocusable = false
        addView(status)
        visibility = View.GONE
    }
    private val gestures = label(context, 11f, MUTED).apply { gravity = Gravity.END or Gravity.CENTER_VERTICAL }
    private val progressRow = row(context).apply {
        addView(progress, LinearLayout.LayoutParams(dp(14), dp(14)).apply { marginEnd = dp(7) })
        addView(notice, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
        visibility = View.GONE
    }
    private val actions = row(context).apply {
        addView(action, LinearLayout.LayoutParams(LinearLayout.LayoutParams.WRAP_CONTENT, dp(36)))
        addView(cancelConfirmation, LinearLayout.LayoutParams(dp(54), dp(36)).apply { marginStart = dp(6) })
        addView(gestures, LinearLayout.LayoutParams(0, dp(36), 1f))
    }
    private val composer = row(context).apply {
        addView(entry, LinearLayout.LayoutParams(0, dp(44), 1f))
        addView(sendButton, LinearLayout.LayoutParams(dp(55), dp(44)).apply { marginStart = dp(6) })
    }
    private val content = column(context).apply {
        addView(transcript, block(top = 5))
        addView(composer, block(top = 6))
        addView(progressRow, block(top = 7))
        addView(actions, block(top = 7))
    }
    private val panel = column(context).apply {
        setPadding(dp(10), dp(7), dp(10), dp(9))
        background = surface(PANEL, 16, BORDER)
        elevation = dp(7).toFloat()
        addView(row(context).apply {
            addView(label(context, 15f, INK).apply {
                text = "CampCat"
                typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
                gravity = Gravity.CENTER_VERTICAL
                maxLines = 1
                ellipsize = TextUtils.TruncateAt.END
                setOnTouchListener(dragListener(context))
            }, LinearLayout.LayoutParams(0, dp(38), 1f))
            addView(fold, LinearLayout.LayoutParams(dp(36), dp(36)))
            addView(close, LinearLayout.LayoutParams(dp(36), dp(36)).apply { marginStart = dp(5) })
        })
        addView(content)
        addOnLayoutChangeListener { _, left, top, right, bottom, oldLeft, oldTop, oldRight, oldBottom ->
            if (right - left != oldRight - oldLeft || bottom - top != oldBottom - oldTop) {
                post { if (attached) adjustPosition() }
            }
        }
    }

    init {
        entry.addTextChangedListener(object : TextWatcher {
            override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) = Unit
            override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) = updateSendButton()
            override fun afterTextChanged(s: Editable?) = Unit
        })
        render("", running = false)
    }

    fun render(
        message: String, running: Boolean, stopping: Boolean = false, confirmation: String? = null,
        gestureCount: Int = 0,
    ) {
        busy = running
        this.confirmation = confirmation.takeUnless { running }
        val asksConfirmation = this.confirmation != null
        val showGestures = gestureCount > 0 && !running
        actions.visibility = if (running || asksConfirmation || showGestures) View.VISIBLE else View.GONE
        action.visibility = if (running || asksConfirmation) View.VISIBLE else View.GONE
        fold.isEnabled = !running && !asksConfirmation
        fold.alpha = if (fold.isEnabled) 1f else 0.4f
        action.text = when {
            stopping -> "停止中"
            running -> "停止"
            else -> "确认执行"
        }
        val actionFill = when {
            running -> STOP_FILL
            asksConfirmation -> WARNING_FILL
            else -> CHIP
        }
        action.background = buttonSurface(actionFill, 9)
        action.setTextColor(if (running) STOP_TEXT else if (asksConfirmation) WARNING else INK)
        action.isEnabled = !stopping
        action.alpha = if (stopping) 0.7f else 1f
        cancelConfirmation.visibility = if (asksConfirmation) View.VISIBLE else View.GONE
        entry.isEnabled = !running
        updateSendButton()
        progress.visibility = if (running) View.VISIBLE else View.GONE
        progressRow.visibility = if (message.isNotBlank()) View.VISIBLE else View.GONE
        notice.visibility = progressRow.visibility
        status.text = message
        status.setTextColor(if (asksConfirmation) WARNING else MUTED)
        gestures.text = if (showGestures) "手势 $gestureCount 次" else ""
        gestures.visibility = if (showGestures) View.VISIBLE else View.GONE
    }

    fun show() {
        if (attached) return
        adjustPosition()
        manager.addView(panel, params)
        attached = true
    }

    fun hide() {
        if (!attached) return
        if (confirmation != null) render("已取消待确认的动作。", running = false)
        endEdit()
        manager.removeViewImmediate(panel)
        attached = false
    }

    fun adjustPosition() = positionAt(params.x, params.y)

    private fun positionAt(x: Int, y: Int) {
        val metrics = manager.currentWindowMetrics
        val insets = metrics.windowInsets.getInsetsIgnoringVisibility(params.fitInsetsTypes)
        val width = (metrics.bounds.width() - insets.left - insets.right).coerceAtLeast(1)
        val height = (metrics.bounds.height() - insets.top - insets.bottom).coerceAtLeast(1)
        val nextWidth = minOf(dp(if (collapsed) COLLAPSED_WIDTH else EXPANDED_WIDTH), width)
        val nextScrollHeight = (height - dp(176)).coerceIn(dp(42), dp(108))
        if (transcript.heightLimit != nextScrollHeight) {
            transcript.heightLimit = nextScrollHeight
            transcript.requestLayout()
        }
        val offsetX = if (x + params.width / 2 > width / 2) params.width - nextWidth else 0
        val maxX = width - nextWidth
        val maxY = (height - panel.height.coerceAtLeast(dp(if (collapsed) 55 else 160))).coerceAtLeast(0)
        val finalX = if (!positioned) (maxX - dp(12)).coerceAtLeast(0) else (x + offsetX).coerceIn(0, maxX)
        val finalY = if (!positioned) maxY / 2 else y.coerceIn(0, maxY)
        val changed = !positioned || params.width != nextWidth || params.x != finalX || params.y != finalY
        params.width = nextWidth
        params.x = finalX
        params.y = finalY
        positioned = true
        if (attached && changed) manager.updateViewLayout(panel, params)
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

    fun record(role: String, text: String, options: List<ConversationOption> = emptyList(), needsConfirmation: Boolean = false) {
        if (chat.size == 6) {
            chat.removeFirst()
            messages.removeViewAt(0)
        }
        chat.addLast(ChatMessage(role, text, options))
        val fromUser = role == "user"
        val bubble = label(panel.context, 13f, if (needsConfirmation) WARNING else INK).apply {
            this.text = text
            contentDescription = "${if (fromUser) "你" else "CampCat"}：$text"
            setPadding(dp(9), dp(6), dp(9), dp(6))
            maxWidth = dp(210)
            val fill = when {
                needsConfirmation -> WARNING_FILL
                fromUser -> USER_BUBBLE
                else -> REPLY_BUBBLE
            }
            background = surface(fill, 10)
        }
        messages.addView(bubble, LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT,
        ).apply {
            gravity = if (fromUser) Gravity.END else Gravity.START
            topMargin = if (messages.childCount == 0) 0 else dp(4)
        })
        transcript.visibility = View.VISIBLE
        scrollToLatest()
    }

    private fun scrollToLatest() {
        transcript.post { transcript.scrollTo(0, (messages.height - transcript.height).coerceAtLeast(0)) }
    }

    private fun toggleCollapsed() {
        if (busy || confirmation != null) return
        endEdit()
        collapsed = !collapsed
        content.visibility = if (collapsed) View.GONE else View.VISIBLE
        fold.text = if (collapsed) "+" else "−"
        fold.contentDescription = if (collapsed) "展开悬浮窗" else "收起悬浮窗"
        panel.setPadding(dp(if (collapsed) 8 else 10), dp(if (collapsed) 4 else 7),
            dp(if (collapsed) 5 else 10), dp(if (collapsed) 4 else 9))
        adjustPosition()
        if (!collapsed) scrollToLatest()
    }

    private fun updateSendButton() {
        sendButton.isEnabled = !busy && entry.text?.isNotBlank() == true
        sendButton.alpha = if (sendButton.isEnabled) 1f else 0.45f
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
                        positionAt(startX + x, startY + y)
                    }
                }
            }
            true
        }
    }

    private fun column(context: Context) = LinearLayout(context).apply { orientation = LinearLayout.VERTICAL }

    private fun row(context: Context) = LinearLayout(context).apply { gravity = Gravity.CENTER_VERTICAL }

    private fun block(top: Int) = LinearLayout.LayoutParams(
        LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT,
    ).apply { topMargin = dp(top) }

    private fun label(context: Context, size: Float, color: Int) = TextView(context).apply {
        setTextSize(TypedValue.COMPLEX_UNIT_SP, size)
        setTextColor(color)
        includeFontPadding = false
    }

    private fun control(context: Context, caption: String, fill: Int, ink: Int, radius: Int = 9) = Button(context).apply {
        text = caption
        isAllCaps = false
        minWidth = 0
        minimumWidth = 0
        minHeight = 0
        minimumHeight = 0
        includeFontPadding = false
        stateListAnimator = null
        background = buttonSurface(fill, radius)
        setPadding(dp(10), 0, dp(10), 0)
        setTextSize(TypedValue.COMPLEX_UNIT_SP, 13f)
        setTextColor(ink)
    }

    private fun buttonSurface(fill: Int, radius: Int) = RippleDrawable(
        ColorStateList.valueOf(0x33ffffff), surface(fill, radius), surface(Color.WHITE, radius),
    )

    private fun surface(fill: Int, radius: Int, stroke: Int? = null) = GradientDrawable().apply {
        setColor(fill)
        cornerRadius = dp(radius).toFloat()
        if (stroke != null) setStroke(dp(1), stroke)
    }

    private fun dp(value: Int) = (density * value).roundToInt()

    private class ChatScroll(context: Context) : ScrollView(context) {
        var heightLimit = Int.MAX_VALUE

        override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
            val limit = if (MeasureSpec.getMode(heightMeasureSpec) == MeasureSpec.UNSPECIFIED) heightLimit
                else minOf(heightLimit, MeasureSpec.getSize(heightMeasureSpec))
            super.onMeasure(widthMeasureSpec, MeasureSpec.makeMeasureSpec(limit, MeasureSpec.AT_MOST))
        }
    }

    private companion object {
        const val EXPANDED_WIDTH = 264
        const val COLLAPSED_WIDTH = 166
        const val PANEL = 0xff111e26.toInt()
        const val FIELD = 0xff152630.toInt()
        const val BORDER = 0xff344b55.toInt()
        const val CHIP = 0xff24343d.toInt()
        const val REPLY_BUBBLE = 0xff1e303a.toInt()
        const val USER_BUBBLE = 0xff22504c.toInt()
        const val INK = 0xfff0f6f6.toInt()
        const val MUTED = 0xffb2c5ca.toInt()
        const val ACCENT = 0xff83e2ca.toInt()
        const val ON_ACCENT = 0xff112923.toInt()
        const val WARNING = 0xffffd58f.toInt()
        const val WARNING_FILL = 0xff493c2b.toInt()
        const val STOP_TEXT = 0xffffaaa7.toInt()
        const val STOP_FILL = 0xff482f36.toInt()
    }
}
