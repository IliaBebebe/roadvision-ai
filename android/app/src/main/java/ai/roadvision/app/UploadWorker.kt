package ai.roadvision.app

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import androidx.work.CoroutineWorker
import androidx.work.WorkerParameters
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext
import okhttp3.Dns
import okhttp3.HttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.io.RandomAccessFile
import java.net.Proxy
import java.security.MessageDigest
import java.util.UUID
import java.util.concurrent.TimeUnit

private val JSON_MEDIA = "application/json; charset=utf-8".toMediaType()
private val CHUNK_MEDIA = "application/octet-stream".toMediaType()

class UploadRejected(val status: Int, val code: String, override val message: String) : IOException(message)

class UploadClient(
    private val client: OkHttpClient,
    private val address: HttpUrl,
    private val token: String,
) {
    private fun request(method: String, path: List<String>, body: RequestBody? = null): JSONObject {
        val url = address.toString().trimEnd('/').let { "$it/api/v1" }
        val builder = Request.Builder().url(url + "/" + path.joinToString("/")).method(method, body)
        if (token.isNotEmpty()) builder.header("Authorization", "Bearer $token")
        val request = builder.build()
        client.newCall(request).execute().use { response ->
            val content = response.body?.string().orEmpty()
            if (!response.isSuccessful) {
                val error = runCatching { JSONObject(content) }.getOrNull()
                throw UploadRejected(
                    response.code, error?.optString("code").orEmpty(),
                    error?.optString("message")?.takeIf { it.isNotEmpty() } ?: "Сервер ответил HTTP ${response.code}",
                )
            }
            return try {
                JSONObject(content)
            } catch (error: org.json.JSONException) {
                throw IOException("Не удалось прочитать ответ сервера", error)
            }
        }
    }

    fun checkAccess(): Boolean = request("GET", listOf("uploads", "access")).optString("status") == "ok"

    fun enroll(invitation: String, key: String): UUID {
        val payload = JSONObject().put("invitation", invitation).put("installation_key", key)
        val receipt = request("POST", listOf("devices", "enroll"), payload.toString().toRequestBody(JSON_MEDIA))
        return UUID.fromString(receipt.getString("device_id"))
    }

    suspend fun upload(id: String, archive: File, onProgress: suspend (Int) -> Unit) {
        val size = archive.length()
        require(size > 0)
        val descriptor = JSONObject()
            .put("trip_id", id)
            .put("filename", archive.name)
            .put("total_size", size)
            .put("sha256", sha256(archive))
            .put("schema_version", "1.0")
        val state = request("POST", listOf("uploads"), descriptor.toString().toRequestBody(JSON_MEDIA))
        val uploadId = UUID.fromString(state.getString("upload_id")).toString()
        val chunkSize = state.getInt("chunk_size_bytes")
        if (chunkSize !in 1..8 * 1024 * 1024) throw IOException("Сервер сообщил неверный размер части")
        val missing = state.getJSONArray("missing_chunk_indices")
        val chunkCount = (size - 1) / chunkSize + 1
        val indices = (0 until missing.length()).map(missing::getInt)
        if (indices.distinct().size != indices.size || indices.any { it < 0 || it >= chunkCount }) {
            throw IOException("Сервер вернул неверный список частей")
        }

        fun length(index: Int) = minOf(chunkSize.toLong(), size - index.toLong() * chunkSize).toInt()
        var sent = size - indices.sumOf { length(it).toLong() }
        onProgress((sent * 100 / size).toInt())
        RandomAccessFile(archive, "r").use { source ->
            for (index in indices) {
                currentCoroutineContext().ensureActive()
                val bytes = ByteArray(length(index))
                source.seek(index.toLong() * chunkSize)
                source.readFully(bytes)
                request("PUT", listOf("uploads", uploadId, "chunks", index.toString()), bytes.toRequestBody(CHUNK_MEDIA))
                sent += bytes.size
                onProgress((sent * 100 / size).toInt())
            }
        }
        currentCoroutineContext().ensureActive()
        val receipt = request("POST", listOf("uploads", uploadId, "complete"), ByteArray(0).toRequestBody())
        if (receipt.optString("trip_id") != id) throw IOException("Сервер вернул другой UUID поездки")
    }

    private fun sha256(file: File): String {
        val digest = MessageDigest.getInstance("SHA-256")
        file.inputStream().buffered().use { source ->
            val bytes = ByteArray(128 * 1024)
            while (true) {
                val count = source.read(bytes)
                if (count < 0) break
                digest.update(bytes, 0, count)
            }
        }
        return digest.digest().joinToString("") { "%02x".format(it) }
    }
}

@Suppress("DEPRECATION")
fun selectNetwork(context: Context, address: HttpUrl): Network? {
    val manager = context.getSystemService(ConnectivityManager::class.java)
    if (address.isHttps) return manager.activeNetwork
    // Wi-Fi without Internet can differ from the system's default network.
    val wifi = manager.allNetworks.firstOrNull {
        manager.getNetworkCapabilities(it)?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true
    }
    return wifi ?: manager.activeNetwork
}

fun networkClient(network: Network): OkHttpClient = OkHttpClient.Builder()
    .socketFactory(network.socketFactory)
    .dns(object : Dns {
        override fun lookup(hostname: String) = network.getAllByName(hostname).toList()
    })
    .proxy(Proxy.NO_PROXY)
    .followRedirects(false)
    .followSslRedirects(false)
    .connectTimeout(10, TimeUnit.SECONDS)
    .readTimeout(60, TimeUnit.SECONDS)
    .writeTimeout(30, TimeUnit.SECONDS)
    .build()

class UploadWorker(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {
    override suspend fun doWork(): Result = withContext(Dispatchers.IO) {
        val app = applicationContext as RoadVisionApp
        app.recovery.await()
        val id = inputData.getString("trip_id") ?: return@withContext Result.failure()
        val trip = app.trips.get(id) ?: return@withContext Result.failure()
        if (trip.state == TripState.UPLOADED) return@withContext Result.success()
        val archive = app.archive(id)
        if (!archive.isFile || archive.length() == 0L) {
            app.trips.setState(id, TripState.UPLOAD_ERROR, error = "ZIP поездки не найден")
            return@withContext Result.failure()
        }
        val address = app.serverAddress()
        if (address == null) {
            app.trips.setState(id, TripState.WAITING_SETTINGS, error = "Укажите адрес сервера и токен")
            return@withContext Result.success()
        }
        val network = selectNetwork(app, address)
        if (network == null) {
            app.trips.setState(id, TripState.WAITING_NETWORK, trip.progress)
            return@withContext Result.retry()
        }
        if (app.trips.hasRecording()) return@withContext Result.retry()
        try {
            val client = networkClient(network)
            val token = app.uploadCredential(client, address)
            UploadClient(client, address, token).upload(id, archive) { progress ->
                if (app.trips.hasRecording()) throw IOException("Запись новой поездки")
                app.trips.setState(id, TripState.UPLOADING, progress)
            }
            app.trips.setState(id, TripState.UPLOADED, 100)
            Result.success()
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (error: UploadRejected) {
            val retryable = error.status >= 500 || error.status == 429 || error.code in setOf("chunks_missing", "archive_hash_mismatch")
            val message = when {
                error.status == 401 && app.automaticAddress != null -> "Доступ телефона закрыт. Обратитесь к владельцу сервера"
                error.status == 401 -> "Проверьте токен загрузки в настройках подключения"
                else -> error.message
            }
            app.trips.setState(
                id, if (retryable) TripState.RETRY_WAIT else TripState.UPLOAD_ERROR, error = message,
            )
            if (retryable) Result.retry() else Result.failure()
        } catch (_error: IOException) {
            app.trips.setState(id, TripState.RETRY_WAIT, error = "Сервер недоступен. Отправка повторится")
            Result.retry()
        } catch (_error: IllegalArgumentException) {
            app.trips.setState(id, TripState.UPLOAD_ERROR, error = "Проверьте параметры сервера и архива")
            Result.failure()
        } catch (_error: org.json.JSONException) {
            app.trips.setState(id, TripState.UPLOAD_ERROR, error = "Сервер вернул неверные параметры загрузки")
            Result.failure()
        }
    }
}
