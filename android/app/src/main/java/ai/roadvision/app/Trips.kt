package ai.roadvision.app

import android.app.Application
import android.content.Context
import androidx.room.Dao
import androidx.room.Database
import androidx.room.Entity
import androidx.room.Insert
import androidx.room.PrimaryKey
import androidx.room.Query
import androidx.room.Room
import androidx.room.RoomDatabase
import androidx.room.migration.Migration
import androidx.sqlite.db.SupportSQLiteDatabase
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.workDataOf
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.OkHttpClient
import java.io.File
import java.io.IOException
import java.security.SecureRandom
import java.util.concurrent.TimeUnit

enum class TripState {
    RECORDING, PACKAGING, INTERRUPTED, FAILED_LOCAL, QUEUED, WAITING_SETTINGS,
    WAITING_WIFI, WAITING_NETWORK, UPLOADING, RETRY_WAIT, UPLOAD_ERROR, UPLOADED,
}

@Entity(tableName = "trips")
data class LocalTrip(
    @PrimaryKey val id: String,
    val startedUtcMs: Long,
    val startedElapsedNs: Long,
    val state: TripState = TripState.RECORDING,
    val cameraStartedElapsedNs: Long? = null,
    val cameraFinalizedElapsedNs: Long? = null,
    val gpsPoints: Int = 0,
    val progress: Int = 0,
    val error: String? = null,
    val videoAnchorElapsedNs: Long? = null,
    val videoAnchorUncertaintyNs: Long? = null,
    val videoRecordedDurationNs: Long? = null,
)

@Dao
interface TripsDao {
    @Insert
    suspend fun insert(trip: LocalTrip)

    @Query("SELECT * FROM trips WHERE id = :id")
    suspend fun get(id: String): LocalTrip?

    @Query("SELECT * FROM trips ORDER BY startedUtcMs DESC, id")
    fun observe(): Flow<List<LocalTrip>>

    @Query("SELECT * FROM trips WHERE state NOT IN ('UPLOADED', 'UPLOAD_ERROR', 'FAILED_LOCAL', 'INTERRUPTED')")
    suspend fun recoverable(): List<LocalTrip>

    @Query("SELECT * FROM trips WHERE state IN ('WAITING_SETTINGS', 'WAITING_WIFI', 'WAITING_NETWORK', 'RETRY_WAIT', 'UPLOAD_ERROR')")
    suspend fun waitingForUpload(): List<LocalTrip>

    @Query("SELECT EXISTS(SELECT 1 FROM trips WHERE state = 'RECORDING')")
    suspend fun hasRecording(): Boolean

    @Query("SELECT EXISTS(SELECT 1 FROM trips WHERE state IN ('RECORDING', 'PACKAGING'))")
    suspend fun isSavingTrip(): Boolean

    @Query("""
        UPDATE trips SET state = :state, progress = :progress, error = :error
        WHERE id = :id
    """)
    suspend fun setState(id: String, state: TripState, progress: Int = 0, error: String? = null)

    @Query("""
        UPDATE trips SET cameraStartedElapsedNs = :started, cameraFinalizedElapsedNs = :finalized,
            videoAnchorElapsedNs = :anchor, videoAnchorUncertaintyNs = :uncertainty,
            videoRecordedDurationNs = :duration
        WHERE id = :id
    """)
    suspend fun setCameraEvents(
        id: String, started: Long?, finalized: Long, anchor: Long?, uncertainty: Long?, duration: Long?,
    )

    @Query("UPDATE trips SET gpsPoints = :points WHERE id = :id")
    suspend fun setGpsPoints(id: String, points: Int)
}

@Database(entities = [LocalTrip::class], version = 2)
abstract class TripsDatabase : RoomDatabase() {
    abstract fun trips(): TripsDao
}

private val addVideoClock = object : Migration(1, 2) {
    override fun migrate(db: SupportSQLiteDatabase) {
        db.execSQL("ALTER TABLE trips ADD COLUMN videoAnchorElapsedNs INTEGER")
        db.execSQL("ALTER TABLE trips ADD COLUMN videoAnchorUncertaintyNs INTEGER")
        db.execSQL("ALTER TABLE trips ADD COLUMN videoRecordedDurationNs INTEGER")
    }
}

data class ServerSettings(val address: HttpUrl, val token: String)

fun parseServerAddress(address: String, allowHttp: Boolean): HttpUrl? =
    address.trim().toHttpUrlOrNull()?.takeIf {
        (it.isHttps || allowHttp) && it.username.isEmpty() && it.password.isEmpty() &&
            it.query == null && it.fragment == null
    }

class RoadVisionApp : Application() {
    val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val database by lazy {
        Room.databaseBuilder(this, TripsDatabase::class.java, "roadvision.db")
            .addMigrations(addVideoClock).build()
    }
    val trips get() = database.trips()
    val settings by lazy { getSharedPreferences("server", Context.MODE_PRIVATE) }
    private val bundledAddress by lazy { parseServerAddress(BuildConfig.AUTOMATIC_SERVER, BuildConfig.DEBUG) }
    val automaticAddress by lazy {
        bundledAddress ?: parseServerAddress(settings.getString("automatic_address", "").orEmpty(), BuildConfig.DEBUG)
    }
    internal val updates by lazy { AppUpdates(this) }
    private val activationLock = Mutex()
    val recovery by lazy {
        scope.async {
            for (trip in trips.recoverable()) {
                if (archive(trip.id).isFile) {
                    enqueue(trip.id)
                } else {
                    trips.setState(trip.id, TripState.INTERRUPTED, error = "Запись была прервана")
                }
            }
        }
    }

    override fun onCreate() {
        super.onCreate()
        bundledAddress?.let { address ->
            settings.edit()
                .putString("automatic_address", address.toString())
                .putString("bootstrap_invitation", BuildConfig.DEVICE_INVITATION)
                .apply()
        }
        recovery.start()
        updates.schedule()
    }

    fun tripFolder(id: String) = File(filesDir, "trips/$id")
    fun archive(id: String) = File(tripFolder(id), "trip_$id.zip")

    fun manualServer(): ServerSettings? {
        val address = parseServerAddress(settings.getString("address", "").orEmpty(), BuildConfig.DEBUG)
        val token = settings.getString("token", "").orEmpty()
        return address?.takeIf { token.isNotBlank() }?.let { ServerSettings(it, token) }
    }

    fun serverAddress(): HttpUrl? = automaticAddress ?: manualServer()?.address

    suspend fun uploadCredential(client: OkHttpClient, address: HttpUrl): String {
        if (automaticAddress == null) return manualServer()?.token ?: throw IOException("Подключение изменилось")
        return activationLock.withLock {
            val invitation = BuildConfig.DEVICE_INVITATION.ifEmpty {
                settings.getString("bootstrap_invitation", "").orEmpty()
            }
            if (settings.getString("active_invitation", null) == invitation) {
                settings.getString("automatic_key", null)?.let { return@withLock it }
            }
            val saved = settings.getString("installation_key", null)
            val key = saved ?: SecureRandom().generateSeed(32).joinToString("") { "%02x".format(it) }
            if (saved == null && !settings.edit().putString("installation_key", key).commit()) {
                throw IOException("Не удалось сохранить ключ телефона")
            }
            val id = UploadClient(client, address, "").enroll(invitation, key)
            val token = "rv1.$id.$key"
            if (!settings.edit().putString("automatic_key", token).putString("active_invitation", invitation).commit()) {
                throw IOException("Не удалось сохранить подключение")
            }
            token
        }
    }

    fun enqueue(id: String, restart: Boolean = false) {
        val builder = OneTimeWorkRequestBuilder<UploadWorker>()
            .setInputData(workDataOf("trip_id" to id))
            .setBackoffCriteria(BackoffPolicy.LINEAR, 20, TimeUnit.SECONDS)
        if (serverAddress()?.isHttps == true) {
            builder.setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
        }
        val policy = if (restart) ExistingWorkPolicy.REPLACE else ExistingWorkPolicy.KEEP
        WorkManager.getInstance(this).enqueueUniqueWork("upload:$id", policy, builder.build())
    }
}
