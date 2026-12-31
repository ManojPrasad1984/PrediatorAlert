package app.watchdog

import android.content.Context
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.RippleDrawable
import android.content.res.ColorStateList
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.Switch
import android.widget.TextView

/** Small building blocks, so the app needs no user-interface library. */
class Ui(private val c: Context) {
    fun dp(v: Int) = (v * c.resources.displayMetrics.density).toInt()
    fun color(id: Int) = c.getColor(id)

    private fun shape(fill: Int, stroke: Int? = null) = GradientDrawable().apply {
        cornerRadius = dp(12).toFloat()
        setColor(fill)
        stroke?.let { setStroke(dp(1), it) }
    }

    fun column(vararg children: View, pad: Int = 0) = LinearLayout(c).apply {
        orientation = LinearLayout.VERTICAL
        setPadding(dp(pad), dp(pad), dp(pad), dp(pad))
        children.forEach { if (it.layoutParams != null) addView(it) else addView(it, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT)) }
    }

    fun row(vararg children: View) = LinearLayout(c).apply {
        gravity = Gravity.CENTER_VERTICAL
        children.forEach { addView(it, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f)) }
    }

    fun card(vararg children: View) = column(*children, pad = 16).apply {
        background = shape(color(R.color.card), color(R.color.line))
        layoutParams = LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { bottomMargin = dp(12) }
    }

    fun text(s: CharSequence, size: Float = 16f, color: Int = R.color.ink, bold: Boolean = false) = TextView(c).apply {
        text = s
        textSize = size
        setTextColor(color(color))
        if (bold) typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
        setPadding(0, dp(2), 0, dp(2))
    }

    fun heading(s: String) = text(s, 18f, bold = true)
    fun note(s: String) = text(s, 14f, R.color.soft)

    fun button(s: String, main: Boolean = false, onClick: () -> Unit) = Button(c, null, 0).apply {
        text = s
        textSize = 16f
        isAllCaps = false
        gravity = Gravity.CENTER
        isClickable = true
        isFocusable = true
        minimumHeight = dp(52)
        setPadding(dp(16), dp(12), dp(16), dp(12))
        typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
        setTextColor(color(if (main) R.color.on_accent else R.color.accent))
        background = RippleDrawable(
            ColorStateList.valueOf(color(R.color.line)),
            if (main) shape(color(R.color.accent)) else shape(color(R.color.card), color(R.color.accent)), null,
        )
        layoutParams = LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = dp(10) }
        setOnClickListener { onClick() }
    }

    fun check(s: String, on: Boolean, onChange: (Boolean) -> Unit = {}) = CheckBox(c).apply {
        text = s
        textSize = 16f
        isChecked = on
        minHeight = dp(48)
        setOnCheckedChangeListener { _, v -> onChange(v) }
    }

    fun switch(s: String, on: Boolean, onChange: (Boolean) -> Unit) = Switch(c).apply {
        text = s
        textSize = 18f
        typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
        isChecked = on
        minHeight = dp(48)
        setOnCheckedChangeListener { _, v -> onChange(v) }
    }

    fun field(value: String, hint: String = "", type: Int = InputType.TYPE_CLASS_TEXT) = EditText(c).apply {
        inputType = type
        setText(value)
        this.hint = hint
        textSize = 16f
        minHeight = dp(48)
        isSaveEnabled = false // a password must not end up in the saved state
        importantForAutofill = View.IMPORTANT_FOR_AUTOFILL_NO
    }

    fun labelled(label: String, field: EditText) = column(note(label), field).apply {
        field.id = View.generateViewId()
        (getChildAt(0) as TextView).labelFor = field.id
        setPadding(0, dp(8), dp(8), 0)
    }
}

fun View.shown(on: Boolean) { visibility = if (on) View.VISIBLE else View.GONE }
