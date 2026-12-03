package ai.roadvision.app

import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.content.IntentCompat
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import org.json.JSONException
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.security.MessageDigest
import java.util.concurrent.TimeUnit

private const val MAX_MANIFEST_BYTES = 4096L
private const val MAX_APK_BYTES = 128L * 1024 * 1024
private const val EXTRA_UPDATE_VERSION = "ai.roadvision.app.UPDATE_VERSION"

internal data class ApkRelease(val version: Int, val size: Long, val sha256: String) {
    val fileName get() = "roadvision-$version.apk"

    companion object {
        fun parse(json: String): ApkRelease {
            val data = JSONObject(json)
            require(data.get("schema") == 1)
            val version = data.get("versionCode") as? Int ?: throw JSONException("Invalid versionCode")
            val size = when (val value = data.get("size")) {
                is Int -> value.toLong()
                is Long -> value
                else -> throw JSONException("Invalid size")
            }
            val sha = data.getString("sha256")
            require(version in 1..2_100_000_000 && size in 1..MAX_APK_BYTES &&
                sha.matches(Regex("[0-9a-f]{64}")))
            return ApkRelease(version, size, sha)
        }
    }
}

internal data class InstallUpdateResult(val version: Int, val status: Int, val confirmation: Intent?)

internal class AppUpdates(private val app: RoadVisionApp) {
    private val preferences = app.getSharedPreferences("app_updates", Context.MODE_PRIVATE)
    private val directory = File(app.filesDir, "updates")
    private val mutex = Mutex()
    private val manifestUrl = BuildConfig.UPDATE_MANIFEST_URL.toHttpUrlOrNull()?.takeIf {
        it.isHttps || (BuildConfig.DEBUG && it.host == "10.0.2.2")
    }
    private val client = OkHttpClient.Builder().followRedirects(false)
        .callTimeout(4, TimeUnit.MINUTES).build()
    private val online = Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()
    private val installer get() = app.packageManager.packageInstaller
    val ready = MutableStateFlow(preferences.getInt("ready_version", 0).takeIf {
        it > BuildConfig.VERSION_CODE && apk(it).isFile
    } ?: 0)
    val result = MutableStateFlow<InstallUpdateResult?>(null)
    var installingVersion = 0
        private set
    var attemptedVersion = 0
        private set

    fun schedule() {
        if (manifestUrl == null) return
        val request = PeriodicWorkRequestBuilder<AppUpdateWorker>(6, TimeUnit.HOURS)
            .setConstraints(online).build()
        WorkManager.getInstance(app).enqueueUniquePeriodicWork("app-update-periodic", ExistingPeriodicWorkPolicy.KEEP, request)
    }

    fun checkSoon() {
        if (manifestUrl == null) return
        val request = OneTimeWorkRequestBuilder<AppUpdateWorker>().setConstraints(online).build()
        WorkManager.getInstance(app).enqueueUniqueWork("app-update-check", ExistingWorkPolicy.KEEP, request)
    }

    suspend fun download() = mutex.withLock {
        val url = manifestUrl ?: return@withLock
        directory.listFiles()?.filter { file ->
            val version = file.name.removePrefix("roadvision-").removeSuffix(".apk").toIntOrNull()
            version != null && version <= BuildConfig.VERSION_CODE
        }?.forEach { it.delete() }
        val release = client.newCall(Request.Builder().url(url).header("Cache-Control", "no-cache").build())
            .execute().use { response ->
                if (!response.isSuccessful) throw IOException("Update index unavailable")
                val body = response.body ?: throw IOException("Empty update index")
                val source = body.source()
                if (source.request(MAX_MANIFEST_BYTES + 1)) throw IOException("Oversized update index")
                ApkRelease.parse(source.readUtf8())
            }
        if (release.version <= maxOf(BuildConfig.VERSION_CODE, ready.value)) return@withLock

        check(directory.mkdirs() || directory.isDirectory)
        val sourceUrl = url.resolve(release.fileName) ?: throw IOException("Invalid release URL")
        val temporary = File(directory, "download.part.apk")
        try {
            val digest = MessageDigest.getInstance("SHA-256")
            client.newCall(Request.Builder().url(sourceUrl).build()).execute().use { response ->
                if (!response.isSuccessful) throw IOException("APK unavailable")
                val body = response.body ?: throw IOException("Empty APK")
                body.byteStream().use { input ->
                    temporary.outputStream().buffered().use { output ->
                        var total = 0L
                        val buffer = ByteArray(64 * 1024)
                        while (true) {
                            val count = input.read(buffer)
                            if (count < 0) break
                            total += count
                            if (total > release.size) throw IOException("Oversized APK")
                            digest.update(buffer, 0, count)
                            output.write(buffer, 0, count)
                        }
                        if (total != release.size) throw IOException("Incomplete APK")
                    }
                }
            }
            val sha = digest.digest().joinToString("") { "%02x".format(it) }
            require(sha == release.sha256 && trustedApk(temporary, release.version))
            if (!temporary.renameTo(apk(release.version))) throw IOException("Cannot save APK")
            preferences.edit().putInt("ready_version", release.version).apply()
            ready.value = release.version
        } finally {
            temporary.delete()
        }
    }

    @Suppress("DEPRECATION")
    private fun trustedApk(file: File, version: Int): Boolean {
        val flags = PackageManager.GET_SIGNING_CERTIFICATES
        val installed = app.packageManager.getPackageInfo(app.packageName, flags)
        val release = app.packageManager.getPackageArchiveInfo(file.path, flags) ?: return false
        val currentSigners = installed.signingInfo?.apkContentsSigners?.toSet() ?: return false
        val updateSigners = release.signingInfo?.apkContentsSigners?.toSet()
        return release.packageName == app.packageName && release.longVersionCode == version.toLong() &&
            currentSigners.isNotEmpty() && currentSigners == updateSigners
    }

    fun canInstall() = app.packageManager.canRequestPackageInstalls()

    fun eligible(version: Int) = version > BuildConfig.VERSION_CODE &&
        version != attemptedVersion && installingVersion == 0 && canInstall()

    fun retry() {
        if (installingVersion == 0) {
            attemptedVersion = 0
            result.value = null
        }
    }

    fun stage(version: Int): Int {
        val file = apk(version)
        if (!file.isFile) throw IOException("Missing staged APK")
        // These sessions belong to this app's installer. Clean up after an interrupted attempt.
        installer.mySessions.filter { it.appPackageName == app.packageName }.forEach {
            runCatching { installer.abandonSession(it.sessionId) }
        }
        val params = PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL).apply {
            setAppPackageName(app.packageName)
            setSize(file.length())
            if (Build.VERSION.SDK_INT >= 31) setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED)
        }
        val id = installer.createSession(params)
        try {
            installer.openSession(id).use { session ->
                session.openWrite("base.apk", 0, file.length()).use { output ->
                    file.inputStream().use { it.copyTo(output) }
                    session.fsync(output)
                }
            }
            return id
        } catch (error: Exception) {
            abandon(id)
            throw error
        }
    }

    fun abandon(id: Int) {
        runCatching { installer.abandonSession(id) }
    }

    fun commit(id: Int, version: Int) {
        attemptedVersion = version
        installingVersion = version
        val intent = Intent(app, UpdateResultReceiver::class.java).putExtra(EXTRA_UPDATE_VERSION, version)
        val callback = PendingIntent.getBroadcast(app, id, intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_MUTABLE)
        try {
            installer.openSession(id).use { it.commit(callback.intentSender) }
        } catch (error: Exception) {
            abandon(id)
            receiveResult(InstallUpdateResult(version, PackageInstaller.STATUS_FAILURE, null))
        }
    }

    fun receiveResult(outcome: InstallUpdateResult) {
        if (outcome.version <= BuildConfig.VERSION_CODE) return
        installingVersion = if (outcome.status == PackageInstaller.STATUS_PENDING_USER_ACTION &&
            outcome.confirmation != null) outcome.version else 0
        attemptedVersion = outcome.version
        result.value = outcome
    }

    fun stageFailed(version: Int) {
        attemptedVersion = version
        result.value = InstallUpdateResult(version, PackageInstaller.STATUS_FAILURE, null)
    }

    private fun apk(version: Int) = File(directory, "roadvision-$version.apk")
}

class AppUpdateWorker(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {
    override suspend fun doWork(): Result = withContext(Dispatchers.IO) {
        try {
            (applicationContext as RoadVisionApp).updates.download()
            Result.success()
        } catch (_error: IOException) {
            Result.retry()
        } catch (_error: IllegalArgumentException) {
            Result.failure()
        } catch (_error: JSONException) {
            Result.failure()
        } catch (_error: IllegalStateException) {
            Result.failure()
        }
    }
}

class UpdateResultReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val app = context.applicationContext as RoadVisionApp
        app.updates.receiveResult(InstallUpdateResult(
            intent.getIntExtra(EXTRA_UPDATE_VERSION, 0),
            intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE),
            IntentCompat.getParcelableExtra(intent, Intent.EXTRA_INTENT, Intent::class.java),
        ))
    }
}
