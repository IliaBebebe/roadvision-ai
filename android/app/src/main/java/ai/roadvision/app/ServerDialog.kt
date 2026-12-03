package ai.roadvision.app

import android.app.AlertDialog
import android.text.InputType
import android.view.View
import android.view.WindowManager
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.activity.ComponentActivity
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.IOException
import java.util.concurrent.TimeUnit
import kotlin.math.roundToInt

fun showServerDialog(activity: ComponentActivity, onSaved: () -> Unit) = with(activity) {
    val app = application as RoadVisionApp
    val padding = (24 * resources.displayMetrics.density).roundToInt()
    val gap = (12 * resources.displayMetrics.density).roundToInt()
    val fields = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        setPadding(padding, gap, padding, gap)
    }
    fun hint(message: Int) = TextView(this).apply { setText(message); textSize = 14f }
    fun field(label: Int, inputKind: Int, value: String, placeholder: String = ""): EditText {
        val entry = EditText(this).apply {
            id = View.generateViewId()
            setSingleLine(true)
            inputType = InputType.TYPE_CLASS_TEXT or inputKind
            importantForAutofill = View.IMPORTANT_FOR_AUTOFILL_NO
            hint = placeholder
            setText(value)
        }
        fields.addView(TextView(this).apply {
            setText(label)
            labelFor = entry.id
            setPadding(0, gap, 0, 0)
        })
        fields.addView(entry)
        return entry
    }
    fields.addView(hint(R.string.connection_instructions))
    val address = field(R.string.server_address, InputType.TYPE_TEXT_VARIATION_URI,
        app.settings.getString("address", "").orEmpty(), "http://192.168.1.10:8000")
    val token = field(R.string.server_token, InputType.TYPE_TEXT_VARIATION_PASSWORD,
        app.settings.getString("token", "").orEmpty())
    val feedback = TextView(this).apply {
        accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE
        setPadding(0, gap, 0, 0)
        visibility = View.GONE
    }
    fields.addView(feedback)
    val scroll = ScrollView(this).apply { addView(fields); isFillViewport = true }
    val dialog = AlertDialog.Builder(this).setTitle(R.string.server).setView(scroll)
        .setPositiveButton(R.string.save, null).setNegativeButton(R.string.cancel, null)
        .setNeutralButton(R.string.check_connection, null).create()

    fun credentials(): ServerSettings? {
        val url = parseServerAddress(address.text.toString(), BuildConfig.DEBUG)
        if (url == null) {
            address.error = getString(R.string.invalid_address)
            address.requestFocus()
            return null
        }
        val key = token.text.toString().trim()
        if (key.isEmpty() || key.any { it.code !in 33..126 }) {
            token.error = getString(R.string.invalid_token)
            token.requestFocus()
            return null
        }
        return ServerSettings(url, key)
    }

    dialog.setOnShowListener {
        dialog.window?.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE or
            WindowManager.LayoutParams.SOFT_INPUT_STATE_ALWAYS_HIDDEN)
        val save = dialog.getButton(AlertDialog.BUTTON_POSITIVE)
        val check = dialog.getButton(AlertDialog.BUTTON_NEUTRAL)
        save.setOnClickListener {
            val settings = credentials() ?: return@setOnClickListener
            app.settings.edit().putString("address", settings.address.toString()).putString("token", settings.token).apply()
            app.scope.launch {
                app.trips.waitingForUpload().filter { app.archive(it.id).isFile }.forEach {
                    app.enqueue(it.id, restart = it.state != TripState.UPLOAD_ERROR)
                }
            }
            onSaved()
            dialog.dismiss()
        }
        check.setOnClickListener {
            val settings = credentials() ?: return@setOnClickListener
            val controls = listOf(check, save, address, token)
            controls.forEach { it.isEnabled = false }
            feedback.visibility = View.VISIBLE
            feedback.setText(R.string.checking_connection)
            lifecycleScope.launch {
                val message = withContext(Dispatchers.IO) { checkServer(app, settings) }
                if (dialog.isShowing) {
                    feedback.setText(message)
                    controls.forEach { it.isEnabled = true }
                    scroll.post { scroll.smoothScrollTo(0, feedback.bottom) }
                }
            }
        }
    }
    dialog.show()
}

private fun checkServer(app: RoadVisionApp, settings: ServerSettings): Int {
    val network = selectNetwork(app, settings.address) ?: return R.string.connection_network_needed
    val client = networkClient(network).newBuilder().callTimeout(6, TimeUnit.SECONDS).build()
    return try {
        if (UploadClient(client, settings.address, settings.token).checkAccess()) R.string.connection_ready
        else R.string.connection_wrong_server
    } catch (error: UploadRejected) {
        when (error.status) {
            401, 403 -> R.string.connection_denied
            404 -> R.string.connection_wrong_server
            503 -> R.string.connection_server_busy
            else -> R.string.connection_server_error
        }
    } catch (_error: IOException) {
        R.string.connection_unreachable
    }
}
