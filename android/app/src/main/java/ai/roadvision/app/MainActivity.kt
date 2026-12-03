package ai.roadvision.app

import android.Manifest
import android.annotation.SuppressLint
import android.content.ActivityNotFoundException
import android.content.ClipData
import android.content.Intent
import android.app.AlertDialog
import android.content.pm.PackageManager
import android.content.pm.PackageInstaller
import android.content.res.Configuration
import android.content.res.ColorStateList
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.RippleDrawable
import android.net.Uri
import android.location.Location
import android.location.LocationListener
import android.location.LocationManager
import android.os.Bundle
import android.os.Looper
import android.os.SystemClock
import android.provider.Settings
import android.text.format.Formatter
import android.view.Gravity
import android.view.View
import android.view.WindowManager
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.ProgressBar
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.camera.core.CameraSelector
import androidx.camera.core.Preview
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.video.FileOutputOptions
import androidx.camera.video.Quality
import androidx.camera.video.QualitySelector
import androidx.camera.video.Recorder
import androidx.camera.video.Recording
import androidx.camera.video.VideoCapture
import androidx.camera.video.VideoRecordEvent
import androidx.camera.view.PreviewView
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.BufferedWriter
import java.io.File
import java.io.IOException
import java.text.DateFormat
import java.util.Date
import java.util.Locale
import java.util.UUID
import kotlin.math.roundToInt

private const val MIN_START_BYTES = 128L * 1024 * 1024
private const val GPS_ACCURACY_LIMIT_M = 20
private val ink = Color.rgb(21, 40, 55)
private val slate = Color.rgb(73, 93, 106)
private val green = Color.rgb(23, 104, 71)
private val red = Color.rgb(157, 51, 44)
private val amber = Color.rgb(127, 79, 21)
private val line = Color.rgb(208, 221, 230)
private val softGreen = Color.rgb(225, 240, 231)
private val paper = Color.rgb(241, 245, 248)

class TripFileProvider : FileProvider()

class MainActivity : ComponentActivity() {
    private val app get() = application as RoadVisionApp
    private val cameraExecutor by lazy { ContextCompat.getMainExecutor(this) }
    private lateinit var preview: PreviewView
    private lateinit var captureContent: LinearLayout
    private lateinit var readingsPanel: LinearLayout
    private lateinit var cameraFrame: FrameLayout
    private lateinit var cameraPlaceholder: TextView
    private lateinit var statusLabel: TextView
    private lateinit var timerLabel: TextView
    private lateinit var distanceLabel: TextView
    private lateinit var gpsLabel: TextView
    private lateinit var storageLabel: TextView
    private lateinit var actionHint: TextView
    private lateinit var recordButton: Button
    private lateinit var gpsButton: Button
    private lateinit var connectionButton: Button
    private lateinit var connectionStatus: TextView
    private lateinit var updatesButton: Button
    private lateinit var tripList: LinearLayout
    private lateinit var captureScroll: ScrollView
    private lateinit var tripsScroll: ScrollView
    private lateinit var captureActions: LinearLayout
    private lateinit var captureTab: Button
    private lateinit var tripsTab: Button
    private var camera: VideoCapture<Recorder>? = null
    private var binding = false
    private var preparing = false
    private var active: Capture? = null
    private var reviewedTripId: String? = null
    private var showingTrips = false
    private var updateJob: Job? = null
    private var promptedUpdate = 0
    private var restoringTrips = 0

    private val permissions = registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
        if (cameraAllowed()) openCamera() else setStatus(getString(R.string.camera_permission_needed), amber)
        refreshButton()
        updateMetrics()
    }

    private class Capture(val trip: LocalTrip, val gpsFile: File) {
        var recording: Recording? = null
        var videoClock: VideoClock? = null
        var startEventNs: Long? = null
        var gpsWriter: BufferedWriter? = null
        var listener: LocationListener? = null
        var previousPoint: Location? = null
        var distanceM = 0.0
        var distanceKnown = false
        var durationNs = 0L
        var points = 0
        var stopping = false
        var gpsWriteFailed = false
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        createScreen()
        showPage(savedInstanceState?.getBoolean("showing_trips") == true)
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (showingTrips) {
                    showPage(false)
                    captureTab.requestFocus()
                } else if (active == null && !preparing) {
                    isEnabled = false
                    onBackPressedDispatcher.onBackPressed()
                    isEnabled = true
                } else if (active?.stopping == false) {
                    AlertDialog.Builder(this@MainActivity)
                        .setTitle("Завершить запись?")
                        .setMessage("Приложение сохранит поездку и подготовит ZIP.")
                        .setNegativeButton("Продолжить запись", null)
                        .setPositiveButton(R.string.stop_recording) { _, _ -> stopCapture() }
                        .show()
                }
            }
        })
        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                app.trips.observe().collect { trips ->
                    showTrips(trips)
                    tryApplyUpdate()
                }
            }
        }
        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.RESUMED) {
                launch {
                    app.updates.ready.collect {
                        refreshUpdateButton()
                        tryApplyUpdate()
                    }
                }
                launch { app.updates.result.collect { handleUpdateResult(it) } }
            }
        }
        app.updates.checkSoon()
        if (cameraAllowed()) openCamera()
    }

    override fun onSaveInstanceState(outState: Bundle) {
        outState.putBoolean("showing_trips", showingTrips)
        super.onSaveInstanceState(outState)
    }

    override fun onResume() {
        super.onResume()
        if (cameraAllowed()) openCamera()
        refreshButton()
        refreshUpdateButton()
        updateMetrics()
        tryApplyUpdate()
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        layoutCapture(newConfig)
        if (active == null) preview.display?.let { camera?.targetRotation = it.rotation }
    }

    override fun onStop() {
        stopCapture()
        super.onStop()
    }

    private fun cameraAllowed() =
        ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED

    private fun locationAllowed() =
        ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_FINE_LOCATION) ==
            PackageManager.PERMISSION_GRANTED

    private fun openCamera() {
        if (binding || camera != null || isDestroyed) return
        binding = true
        setStatus("Подключаем камеру…")
        refreshButton()
        val provider = ProcessCameraProvider.getInstance(this)
        provider.addListener({
            binding = false
            if (isDestroyed) return@addListener
            try {
                val finder = Preview.Builder().build().apply { surfaceProvider = preview.surfaceProvider }
                val recorder = Recorder.Builder()
                    .setQualitySelector(QualitySelector.fromOrderedList(listOf(Quality.FHD, Quality.HD, Quality.SD)))
                    .build()
                val capture = VideoCapture.withOutput(recorder)
                provider.get().bindToLifecycle(this, CameraSelector.DEFAULT_BACK_CAMERA, finder, capture)
                camera = capture
                setStatus("Камера готова")
            } catch (_error: Exception) {
                setStatus("Камера недоступна. Попробуйте подключить её снова.", red)
            }
            refreshButton()
        }, cameraExecutor)
    }

    private fun pressRecord(allowWithoutGps: Boolean = false) {
        if (app.updates.installingVersion != 0) return
        if (active != null) {
            stopCapture()
            return
        }
        if (preparing) return
        if (!cameraAllowed()) {
            requestAccess(Manifest.permission.CAMERA)
            return
        }
        val capture = camera ?: run {
            openCamera()
            return
        }
        if (app.filesDir.usableSpace < MIN_START_BYTES) {
            setStatus("Освободите минимум 128 МиБ для записи.", red)
            return
        }
        if (!allowWithoutGps && (!locationAllowed() || !gpsEnabled())) {
            AlertDialog.Builder(this)
                .setTitle("Записать без GPS?")
                .setMessage("Видео сохранится, но маршрут поездки не появится.")
                .setNegativeButton("Включить GPS") { _, _ -> openGpsAccess() }
                .setPositiveButton("Записать без GPS") { _, _ -> pressRecord(allowWithoutGps = true) }
                .show()
            return
        }
        preparing = true
        reviewedTripId = null
        setStatus("Готовим запись…")
        refreshButton()
        lifecycleScope.launch {
            val trip = LocalTrip(UUID.randomUUID().toString(), System.currentTimeMillis(), SystemClock.elapsedRealtimeNanos())
            try {
                app.recovery.await()
                app.trips.insert(trip)
                if (!lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED)) {
                    app.trips.setState(trip.id, TripState.INTERRUPTED, error = "Запись прервана перед запуском")
                    return@launch
                }
                beginCapture(trip, capture)
            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                throw cancelled
            } catch (_error: Exception) {
                active?.takeIf { it.trip.id == trip.id }?.let { closeGps(it) }
                active = null
                window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
                app.trips.setState(trip.id, TripState.FAILED_LOCAL, error = "Камера не начала запись")
                setStatus("Не удалось начать запись. Попробуйте ещё раз.", red)
            } finally {
                preparing = false
                refreshButton()
                tryApplyUpdate()
            }
        }
    }

    @SuppressLint("MissingPermission")
    private fun beginCapture(trip: LocalTrip, video: VideoCapture<Recorder>) {
        val folder = app.tripFolder(trip.id)
        check(folder.mkdirs() || folder.isDirectory)
        val session = Capture(trip, File(folder, "gps.csv"))
        active = session
        session.gpsWriter = session.gpsFile.bufferedWriter(Charsets.UTF_8)
        session.gpsWriter?.apply { appendLine(GPS_HEADER); flush() }
        preview.display?.let { video.targetRotation = it.rotation }
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        setStatus("Запускаем запись…")
        val pending = video.output
            .prepareRecording(this, FileOutputOptions.Builder(File(folder, "video.mp4")).build())
        startGps(session)
        session.videoClock = VideoClock(SystemClock.elapsedRealtimeNanos(), System.nanoTime())
        // Sample the event clock before the main thread can delay delivery.
        session.recording = pending.start({ it.run() }) { event ->
            val elapsedNs = SystemClock.elapsedRealtimeNanos()
            val uptimeNs = System.nanoTime()
            cameraExecutor.execute { onVideoEvent(session, event, elapsedNs, uptimeNs) }
        }
    }

    private fun onVideoEvent(session: Capture, event: VideoRecordEvent, elapsedNs: Long, uptimeNs: Long) {
        if (active !== session) return
        session.durationNs = event.recordingStats.recordedDurationNanos
        when (event) {
            is VideoRecordEvent.Start -> {
                session.startEventNs = elapsedNs
                if (!session.stopping) setStatus("Идёт запись", red)
            }
            is VideoRecordEvent.Status -> {
                if (event.recordingStats.numBytesRecorded > 0) {
                    session.videoClock?.observe(elapsedNs, session.durationNs)
                }
            }
            is VideoRecordEvent.Finalize -> {
                val anchor = if (event.hasError()) null else session.videoClock?.estimate(elapsedNs, uptimeNs)
                closeGps(session)
                active = null
                reviewedTripId = session.trip.id
                window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
                refreshButton()
                if (event.hasError() || session.gpsWriteFailed) {
                    setStatus("Запись прервана. Попробуйте восстановить ZIP в «Поездках».", red)
                } else {
                    setStatus("Видео сохранено. Готовим ZIP…")
                }
                app.scope.launch {
                    app.trips.setCameraEvents(
                        session.trip.id, session.startEventNs, elapsedNs,
                        anchor?.elapsedNs, anchor?.uncertaintyNs, session.durationNs.takeIf { anchor != null },
                    )
                    app.trips.setGpsPoints(session.trip.id, session.points)
                    if (event.hasError() || session.gpsWriteFailed) {
                        app.trips.setState(
                            session.trip.id, TripState.INTERRUPTED,
                            error = if (session.gpsWriteFailed) "Не удалось полностью сохранить GPS"
                            else "Камера остановилась с ошибкой ${event.error}",
                        )
                    } else {
                        finalizeTrip(session.trip.id)
                    }
                }
            }
        }
        updateMetrics()
    }

    private fun stopCapture() {
        val session = active ?: return
        if (session.stopping) return
        session.stopping = true
        setStatus("Останавливаем запись…")
        refreshButton()
        session.recording?.stop()
    }

    private fun permissionNeedsSettings(permission: String): Boolean =
        app.settings.getBoolean("requested:$permission", false) && !shouldShowRequestPermissionRationale(permission)

    private fun requestAccess(permission: String) {
        if (permissionNeedsSettings(permission)) {
            startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$packageName")))
            return
        }
        app.settings.edit().putBoolean("requested:$permission", true).apply()
        permissions.launch(if (permission == Manifest.permission.CAMERA) arrayOf(permission)
            else arrayOf(permission, Manifest.permission.ACCESS_COARSE_LOCATION))
    }

    private fun gpsEnabled() = getSystemService(LocationManager::class.java)
        .isProviderEnabled(LocationManager.GPS_PROVIDER)

    private fun openGpsAccess() {
        if (!locationAllowed()) requestAccess(Manifest.permission.ACCESS_FINE_LOCATION)
        else startActivity(Intent(Settings.ACTION_LOCATION_SOURCE_SETTINGS))
    }

    @SuppressLint("MissingPermission")
    private fun startGps(session: Capture) {
        if (!locationAllowed()) return
        val manager = getSystemService(LocationManager::class.java)
        val listener = object : LocationListener {
            override fun onLocationChanged(location: Location) {
                if (active !== session || !location.hasAccuracy() ||
                    location.elapsedRealtimeNanos < session.trip.startedElapsedNs
                ) return
                storeLocation(session, location)
            }

            override fun onProviderEnabled(provider: String) { updateMetrics() }
            override fun onProviderDisabled(provider: String) { updateMetrics() }

            @Deprecated("Compatibility with API 29 location callbacks")
            override fun onStatusChanged(provider: String?, status: Int, extras: Bundle?) = Unit
        }
        try {
            manager.requestLocationUpdates(LocationManager.GPS_PROVIDER, GPS_INTERVAL_MS, 0f, listener, Looper.getMainLooper())
            session.listener = listener
        } catch (_error: SecurityException) {
            updateMetrics()
        } catch (_error: IllegalArgumentException) {
            updateMetrics()
        }
    }

    @Suppress("DEPRECATION")
    private fun storeLocation(session: Capture, location: Location) {
        val row = listOf(
            location.time, location.elapsedRealtimeNanos, location.latitude, location.longitude,
            location.accuracy, if (location.hasAltitude()) location.altitude else "",
            if (location.hasSpeed()) location.speed else "",
            if (location.hasBearing()) location.bearing else "",
            "gps", location.isFromMockProvider,
        ).joinToString(",")
        try {
            session.gpsWriter?.apply { appendLine(row); flush() } ?: return
            session.points += 1
        } catch (_error: IOException) {
            session.gpsWriteFailed = true
            stopCapture()
            return
        }
        session.previousPoint?.let { previous ->
            val seconds = (location.elapsedRealtimeNanos - previous.elapsedRealtimeNanos) / 1_000_000_000.0
            val distance = previous.distanceTo(location)
            if (seconds > 0 && seconds <= 3 && distance / seconds < 25 &&
                maxOf(previous.accuracy, location.accuracy) <= GPS_ACCURACY_LIMIT_M
            ) {
                session.distanceM += distance
                session.distanceKnown = true
            }
        }
        session.previousPoint = location
        updateMetrics()
    }

    private fun closeGps(session: Capture) {
        session.listener?.let { getSystemService(LocationManager::class.java).removeUpdates(it) }
        try {
            session.gpsWriter?.close()
        } catch (_error: IOException) {
            session.gpsWriteFailed = true
        }
        session.gpsWriter = null
    }

    private suspend fun finalizeTrip(id: String) {
        val trip = app.trips.get(id) ?: return
        app.trips.setState(id, TripState.PACKAGING)
        try {
            if (!app.archive(id).isFile) app.trips.setGpsPoints(id, packageTrip(app, trip))
            val address = app.serverAddress()
            val state = when {
                address == null -> TripState.WAITING_SETTINGS
                selectNetwork(app, address) == null -> TripState.WAITING_NETWORK
                else -> TripState.QUEUED
            }
            app.trips.setState(id, state)
            app.enqueue(id)
        } catch (cancelled: kotlinx.coroutines.CancellationException) {
            throw cancelled
        } catch (_error: Exception) {
            app.trips.setState(id, TripState.FAILED_LOCAL, error = "Не удалось собрать ZIP. Исходники сохранены")
        }
    }

    private fun dp(value: Int) = (resources.displayMetrics.density * value).roundToInt()

    private fun column(padding: Int = 0) = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        setPadding(dp(padding), dp(padding), dp(padding), dp(padding))
    }

    private fun text(size: Float, strong: Boolean = false) = TextView(this).apply {
        textSize = size
        setTextColor(ink)
        if (strong) setTypeface(typeface, Typeface.BOLD)
    }

    private fun surface(color: Int, radius: Int = 12, border: Int? = null) = GradientDrawable().apply {
        setColor(color)
        cornerRadius = dp(radius).toFloat()
        border?.let { setStroke(dp(1), it) }
    }

    private fun secondaryAction(label: String, action: (View) -> Unit) =
        Button(this, null, android.R.attr.borderlessButtonStyle).apply {
            text = label
            isAllCaps = false
            minimumHeight = dp(48)
            setTextColor(green)
            setOnClickListener(action)
        }

    private fun buttonSurface(color: Int) =
        RippleDrawable(ColorStateList.valueOf(0x40000000), surface(color, 12), null)

    private fun contentScroll(content: View) = ScrollView(this).apply {
        addView(content)
    }

    private fun createScreen() {
        val root = column().apply { setBackgroundColor(paper) }
        ViewCompat.setOnApplyWindowInsetsListener(root) { view, insets ->
            val bars = insets.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout())
            view.setPadding(bars.left, bars.top, bars.right, bars.bottom)
            insets
        }
        val header = LinearLayout(this).apply {
            gravity = Gravity.CENTER_VERTICAL
            minimumHeight = dp(56)
            setPadding(dp(16), dp(2), dp(6), dp(2))
        }
        header.addView(text(22f, true).apply {
            setText(R.string.app_name)
            isAccessibilityHeading = true
        }, LinearLayout.LayoutParams(0, -2, 1f))
        connectionButton = secondaryAction(getString(R.string.server)) { showSettings() }
        connectionButton.visibility = if (app.automaticAddress == null) View.VISIBLE else View.GONE
        header.addView(connectionButton)
        root.addView(header)

        val body = FrameLayout(this)
        root.addView(body, LinearLayout.LayoutParams(-1, 0, 1f))
        captureContent = column(16).apply { setPadding(dp(16), dp(4), dp(16), dp(12)) }
        captureScroll = contentScroll(captureContent)
        body.addView(captureScroll, FrameLayout.LayoutParams(-1, -1))

        preview = PreviewView(this).apply {
            implementationMode = PreviewView.ImplementationMode.COMPATIBLE
            contentDescription = getString(R.string.camera_preview)
        }
        cameraFrame = FrameLayout(this).apply {
            background = surface(ink, 16)
            clipToOutline = true
            addView(preview, FrameLayout.LayoutParams(-1, -1))
        }
        cameraPlaceholder = text(16f, true).apply {
            gravity = Gravity.CENTER
            setTextColor(Color.WHITE)
            setPadding(dp(20), dp(12), dp(20), dp(12))
            text = "Предпросмотр камеры"
            importantForAccessibility = View.IMPORTANT_FOR_ACCESSIBILITY_NO
        }
        cameraFrame.addView(cameraPlaceholder, FrameLayout.LayoutParams(-1, -2, Gravity.CENTER))
        captureContent.addView(cameraFrame, LinearLayout.LayoutParams(-1, dp(220)))
        preview.previewStreamState.observe(this) { state ->
            cameraPlaceholder.visibility = if (state == PreviewView.StreamState.STREAMING) View.GONE else View.VISIBLE
        }

        readingsPanel = column(14).apply { background = surface(Color.WHITE, border = line) }
        captureContent.addView(readingsPanel)
        statusLabel = text(17f, true).apply {
            accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE
            setText(R.string.camera_permission_needed)
        }
        readingsPanel.addView(statusLabel)
        val readings = LinearLayout(this).apply {
            setBaselineAligned(false)
            setPadding(0, dp(12), 0, dp(12))
        }
        fun reading(label: String, value: TextView) = column().apply {
            addView(text(14f).apply { text = label; setTextColor(slate) })
            addView(value)
        }
        timerLabel = text(25f, true).apply { fontFeatureSettings = "tnum" }
        distanceLabel = text(25f, true).apply { fontFeatureSettings = "tnum" }
        readings.addView(reading("Длительность", timerLabel), LinearLayout.LayoutParams(0, -2, 1f))
        readings.addView(reading("Дистанция", distanceLabel), LinearLayout.LayoutParams(0, -2, 1f))
        readingsPanel.addView(readings)
        gpsLabel = text(15f, true)
        storageLabel = text(14f).apply {
            setTextColor(slate)
            setPadding(0, dp(4), 0, 0)
        }
        readingsPanel.addView(gpsLabel)
        readingsPanel.addView(storageLabel)
        gpsButton = secondaryAction(getString(R.string.enable_precise_location)) {
            openGpsAccess()
        }
        readingsPanel.addView(gpsButton)
        val history = column(16)
        history.addView(text(25f, true).apply {
            setText(R.string.trips)
            isAccessibilityHeading = true
        })
        connectionStatus = text(14f).apply {
            setTextColor(slate)
            setPadding(0, dp(4), 0, dp(16))
        }
        history.addView(connectionStatus)
        updatesButton = secondaryAction("Обновления приложения") { showUpdates() }
        history.addView(updatesButton)
        tripList = column()
        history.addView(tripList)
        tripsScroll = contentScroll(history)
        body.addView(tripsScroll, FrameLayout.LayoutParams(-1, -1))

        captureActions = column().apply {
            setBackgroundColor(paper)
            setPadding(dp(16), dp(4), dp(16), dp(8))
        }
        actionHint = text(14f).apply {
            setTextColor(slate)
            setPadding(0, 0, 0, dp(6))
            setText(R.string.recording_help)
        }
        captureActions.addView(actionHint)
        recordButton = Button(this).apply {
            isAllCaps = false
            minimumHeight = dp(56)
            textSize = 17f
            stateListAnimator = null
            setPadding(dp(12), dp(8), dp(12), dp(8))
            setTextColor(Color.WHITE)
            setOnClickListener { pressRecord() }
        }
        captureActions.addView(recordButton, LinearLayout.LayoutParams(-1, -2))
        root.addView(captureActions)
        root.addView(View(this).apply { setBackgroundColor(line) }, LinearLayout.LayoutParams(-1, dp(1)))
        val navigation = LinearLayout(this).apply {
            setBackgroundColor(Color.WHITE)
            setPadding(dp(10), dp(4), dp(10), dp(4))
        }
        captureTab = secondaryAction("Запись") { showPage(false) }
        tripsTab = secondaryAction(getString(R.string.trips)) { showPage(true) }
        for (tab in listOf(captureTab, tripsTab)) {
            navigation.addView(tab, LinearLayout.LayoutParams(0, -2, 1f).apply {
                marginStart = dp(3)
                marginEnd = dp(3)
            })
        }
        root.addView(navigation)
        setContentView(root)
        layoutCapture(resources.configuration)
        updateConnection()
        refreshButton()
        updateMetrics()
    }

    private fun layoutCapture(config: Configuration) {
        val sideBySide = config.screenWidthDp >= 600
        captureContent.orientation = if (sideBySide) LinearLayout.HORIZONTAL else LinearLayout.VERTICAL
        actionHint.visibility = if (config.screenHeightDp < 450) View.GONE else View.VISIBLE
        val height = dp((config.screenHeightDp * (if (sideBySide) 0.42f else 0.36f))
            .roundToInt().coerceIn(116, 340))
        cameraFrame.layoutParams = if (sideBySide) LinearLayout.LayoutParams(0, height, 1f)
            else LinearLayout.LayoutParams(-1, height)
        readingsPanel.layoutParams = if (sideBySide) {
            LinearLayout.LayoutParams(0, -2, 1f).apply { marginStart = dp(12) }
        } else {
            LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(12) }
        }
    }

    private fun showPage(trips: Boolean) {
        showingTrips = trips
        captureScroll.visibility = if (trips) View.GONE else View.VISIBLE
        captureActions.visibility = captureScroll.visibility
        tripsScroll.visibility = if (trips) View.VISIBLE else View.GONE
        for ((tab, selected) in listOf(captureTab to !trips, tripsTab to trips)) {
            tab.isSelected = selected
            tab.background = buttonSurface(if (selected) softGreen else Color.WHITE)
        }
    }

    private fun refreshButton() {
        val session = active
        recordButton.text = when {
            app.updates.installingVersion != 0 -> "Устанавливаем обновление…"
            session?.stopping == true -> "Завершаем запись…"
            session != null -> getString(R.string.stop_recording)
            preparing -> "Готовим запись…"
            binding -> "Подключаем камеру…"
            !cameraAllowed() -> if (permissionNeedsSettings(Manifest.permission.CAMERA)) "Настройки доступа к камере"
                else getString(R.string.enable_camera)
            camera == null -> "Подключить камеру"
            else -> getString(R.string.start_recording)
        }
        val enabled = !preparing && !binding && session?.stopping != true && app.updates.installingVersion == 0
        recordButton.background = buttonSurface(if (!enabled) slate else if (session == null) green else red)
        recordButton.isEnabled = enabled
        val canLeaveCapture = !preparing && session == null
        for (button in listOf(connectionButton, tripsTab)) {
            button.isEnabled = canLeaveCapture
            button.alpha = if (canLeaveCapture) 1f else 0.55f
        }
    }

    private fun setStatus(message: String, color: Int = ink) {
        statusLabel.text = message
        statusLabel.setTextColor(color)
    }

    private fun updateConnection() {
        connectionStatus.setText(if (app.serverAddress() == null) R.string.connection_needed else R.string.automatic_upload)
    }

    private fun refreshUpdateButton() {
        updatesButton.text = if (app.updates.ready.value > 0) "Обновление загружено" else "Обновления приложения"
    }

    private fun showUpdates() {
        val updates = app.updates
        if (updates.installingVersion != 0) return
        if (!updates.canInstall()) {
            AlertDialog.Builder(this)
                .setTitle("Разрешить автообновление?")
                .setMessage("Разрешите RoadVision AI устанавливать обновления из своего источника. Это действие требуется один раз.")
                .setNegativeButton(R.string.cancel, null)
                .setPositiveButton("Открыть настройки") { _, _ -> openUpdateSettings() }
                .show()
        } else if (updates.ready.value > 0) {
            updates.retry()
            tryApplyUpdate()
        } else {
            updates.checkSoon()
            Toast.makeText(this, "Версия ${BuildConfig.VERSION_NAME}. Проверяем обновления…", Toast.LENGTH_SHORT).show()
        }
    }

    private fun openUpdateSettings() {
        startActivity(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:$packageName")))
    }

    private fun canApplyUpdateNow() = lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED) &&
        active == null && !preparing && restoringTrips == 0

    private fun tryApplyUpdate() {
        val updates = app.updates
        val version = updates.ready.value
        if (version == 0 || !canApplyUpdateNow() || updateJob?.isActive == true) return
        if (!updates.canInstall()) {
            if (promptedUpdate != version) {
                promptedUpdate = version
                showUpdates()
            }
            return
        }
        if (!updates.eligible(version)) return
        updateJob = lifecycleScope.launch {
            app.recovery.await()
            if (!canApplyUpdateNow() || app.trips.isSavingTrip()) return@launch
            val session = try {
                withContext(Dispatchers.IO) { updates.stage(version) }
            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                throw cancelled
            } catch (_error: Exception) {
                updates.stageFailed(version)
                return@launch
            }
            if (app.trips.isSavingTrip() || !canApplyUpdateNow() || !updates.eligible(version) ||
                version != updates.ready.value
            ) {
                updates.abandon(session)
                return@launch
            }
            updates.commit(session, version)
            refreshButton()
        }
    }

    private fun handleUpdateResult(outcome: InstallUpdateResult?) {
        if (outcome == null) return
        val updates = app.updates
        updates.result.value = null
        refreshButton()
        if (outcome.status == PackageInstaller.STATUS_PENDING_USER_ACTION && outcome.confirmation != null) {
            try {
                startActivity(outcome.confirmation)
            } catch (_error: ActivityNotFoundException) {
                updates.receiveResult(outcome.copy(status = PackageInstaller.STATUS_FAILURE, confirmation = null))
            }
        } else if (outcome.status != PackageInstaller.STATUS_SUCCESS) {
            Toast.makeText(this, "Обновление не установлено. Проверьте раздел «Обновления приложения».",
                Toast.LENGTH_LONG).show()
        }
    }

    private fun updateMetrics() {
        val session = active
        val totalSeconds = (session?.durationNs ?: 0) / 1_000_000_000
        val clock = String.format(Locale.ROOT, "%02d:%02d", totalSeconds / 60, totalSeconds % 60)
        val fix = session?.previousPoint?.takeIf {
            SystemClock.elapsedRealtimeNanos() - it.elapsedRealtimeNanos <= 5_000_000_000
        }
        val precise = locationAllowed()
        val enabled = gpsEnabled()
        val (gps, gpsColor) = when {
            !precise -> "GPS без доступа. Можно записать видео без координат." to amber
            !enabled -> "Геолокация выключена" to amber
            session == null -> "GPS включён" to ink
            fix == null -> "GPS ищет сигнал" to amber
            fix.accuracy > GPS_ACCURACY_LIMIT_M -> "GPS: низкая точность, ±${fix.accuracy.roundToInt()} м" to amber
            else -> "GPS: точность ±${fix.accuracy.roundToInt()} м" to green
        }
        timerLabel.text = clock
        val distance = session?.takeIf { it.distanceKnown }?.let { "≈ ${it.distanceM.roundToInt()} м" }
        distanceLabel.text = distance ?: "—"
        distanceLabel.contentDescription = if (distance == null) "Дистанция пока неизвестна" else null
        gpsLabel.text = gps
        gpsLabel.setTextColor(gpsColor)
        val bytes = app.filesDir.usableSpace
        val space = Formatter.formatFileSize(this, bytes)
        storageLabel.text = if (bytes < MIN_START_BYTES) "Свободно $space. Для старта нужно 128 МиБ." else "Свободно $space"
        storageLabel.setTextColor(if (bytes < MIN_START_BYTES) red else slate)
        gpsButton.visibility = if (session == null && (!precise || !enabled)) View.VISIBLE else View.GONE
        gpsButton.text = when {
            precise -> getString(R.string.enable_gps)
            permissionNeedsSettings(Manifest.permission.ACCESS_FINE_LOCATION) -> "Настройки точной геолокации"
            else -> getString(R.string.enable_precise_location)
        }
    }

    private fun showTrips(trips: List<LocalTrip>) {
        trips.firstOrNull { it.id == reviewedTripId }?.let { trip ->
            when (trip.state) {
                TripState.RECORDING, TripState.PACKAGING -> Unit
                TripState.INTERRUPTED, TripState.FAILED_LOCAL -> {
                    setStatus("Попробуйте восстановить ZIP в «Поездках».", red)
                    reviewedTripId = null
                }
                else -> {
                    setStatus("ZIP сохранён. Статус отправки в «Поездках».", green)
                    reviewedTripId = null
                }
            }
        }
        tripList.removeAllViews()
        if (trips.isEmpty()) {
            val empty = column(16).apply { background = surface(Color.WHITE, border = line) }
            empty.addView(text(17f, true).apply { setText(R.string.empty_trips) })
            empty.addView(text(14f).apply {
                text = "После первой записи здесь появятся архив и статус отправки."
                setTextColor(slate)
                setPadding(0, dp(6), 0, 0)
            })
            empty.addView(secondaryAction("Перейти к записи") {
                showPage(false)
                recordButton.requestFocus()
            })
            tripList.addView(empty)
        }
        for (trip in trips) {
            val row = column(12).apply { background = surface(Color.WHITE, border = line) }
            row.addView(text(14f).apply {
                setTextColor(slate)
                text = DateFormat.getDateTimeInstance(DateFormat.SHORT, DateFormat.SHORT).format(Date(trip.startedUtcMs))
            })
            row.addView(text(17f, true).apply {
                setPadding(0, dp(4), 0, dp(4))
                text = when (trip.state) {
                    TripState.RECORDING -> "Запись"
                    TripState.PACKAGING -> "Готовим ZIP…"
                    TripState.INTERRUPTED -> "Запись прервана"
                    TripState.FAILED_LOCAL -> "Не удалось сохранить поездку"
                    TripState.QUEUED -> "Архив готов к отправке"
                    TripState.WAITING_SETTINGS -> "ZIP на телефоне"
                    TripState.WAITING_WIFI, TripState.WAITING_NETWORK -> "Ждём сеть для отправки"
                    TripState.UPLOADING -> "Отправляем ZIP · ${trip.progress}%"
                    TripState.RETRY_WAIT -> "Ожидает повторной отправки"
                    TripState.UPLOAD_ERROR -> "Ошибка отправки"
                    TripState.UPLOADED -> "Передано на сервер"
                }
                setTextColor(when (trip.state) {
                    TripState.UPLOADED -> green
                    TripState.UPLOAD_ERROR, TripState.FAILED_LOCAL, TripState.INTERRUPTED -> red
                    TripState.WAITING_SETTINGS, TripState.WAITING_WIFI, TripState.WAITING_NETWORK, TripState.RETRY_WAIT -> amber
                    else -> ink
                })
            })
            val archive = app.archive(trip.id)
            val archiveExists = archive.isFile
            row.addView(text(14f).apply {
                val gps = if (trip.gpsPoints == 0) "Без координат" else "GPS-точек: ${trip.gpsPoints}"
                val size = if (archiveExists) " · ZIP ${Formatter.formatFileSize(this@MainActivity, archive.length())}" else ""
                text = if (trip.state == TripState.RECORDING) "Видео и GPS сохраняются на телефоне"
                    else gps + size + (trip.error?.let { "\n$it" } ?: "")
                setTextColor(slate)
            })
            if (trip.state == TripState.UPLOADING) row.addView(ProgressBar(this, null,
                android.R.attr.progressBarStyleHorizontal).apply { progress = trip.progress })
            if (trip.state in setOf(TripState.INTERRUPTED, TripState.FAILED_LOCAL)) {
                row.addView(secondaryAction("Восстановить ZIP") { button ->
                    if (app.updates.installingVersion != 0) return@secondaryAction
                    button.isEnabled = false
                    restoringTrips++
                    app.scope.launch {
                        try {
                            finalizeTrip(trip.id)
                        } finally {
                            withContext(Dispatchers.Main) {
                                restoringTrips--
                                tryApplyUpdate()
                            }
                        }
                    }
                })
            } else if (trip.state == TripState.WAITING_SETTINGS && app.automaticAddress == null) {
                row.addView(secondaryAction("Настроить автоотправку") { showSettings() })
            } else if (trip.state in setOf(
                    TripState.RETRY_WAIT, TripState.UPLOAD_ERROR,
                )) {
                row.addView(secondaryAction("Повторить отправку") { app.enqueue(trip.id, restart = true) })
            }
            if (archiveExists && trip.state != TripState.PACKAGING) {
                row.addView(secondaryAction(getString(R.string.share_zip)) { shareArchive(archive) })
            }
            tripList.addView(row, LinearLayout.LayoutParams(-1, -2).apply { bottomMargin = dp(8) })
        }
    }

    private fun shareArchive(archive: File) {
        if (active != null || preparing) return
        if (!archive.isFile) {
            Toast.makeText(this, "Архив поездки не найден", Toast.LENGTH_SHORT).show()
            return
        }
        val uri = FileProvider.getUriForFile(this, "$packageName.archives", archive)
        val send = Intent(Intent.ACTION_SEND).apply {
            type = "application/zip"
            putExtra(Intent.EXTRA_STREAM, uri)
            clipData = ClipData.newRawUri(archive.name, uri)
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
        try {
            startActivity(Intent.createChooser(send, getString(R.string.share_trip)))
        } catch (_error: ActivityNotFoundException) {
            Toast.makeText(this, "Не найдено приложение для отправки ZIP", Toast.LENGTH_SHORT).show()
        }
    }

    private fun showSettings() {
        if (active == null && !preparing && app.automaticAddress == null) showServerDialog(this, ::updateConnection)
    }
}
