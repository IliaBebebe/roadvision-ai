package ai.roadvision.app

import android.media.MediaExtractor
import android.media.MediaFormat
import android.media.MediaMetadataRetriever
import android.os.Build
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.time.Instant
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream
import kotlin.math.abs

const val GPS_INTERVAL_MS = 1000L
const val GPS_HEADER = "utc_time_ms,elapsed_realtime_ns,lat,lon,horizontal_accuracy_m,altitude_m,speed_mps,bearing_deg,provider,mock"

private fun readVideo(video: File): JSONObject {
    require(video.length() > 0) { "Видеофайл пуст" }
    val extractor = MediaExtractor()
    val retriever = MediaMetadataRetriever()
    try {
        extractor.setDataSource(video.path)
        val index = (0 until extractor.trackCount).firstOrNull {
            extractor.getTrackFormat(it).getString(MediaFormat.KEY_MIME)?.startsWith("video/") == true
        } ?: throw IOException("В файле нет видеодорожки")
        val format = extractor.getTrackFormat(index)
        val codec = when (format.getString(MediaFormat.KEY_MIME)) {
            MediaFormat.MIMETYPE_VIDEO_AVC -> "h264"
            MediaFormat.MIMETYPE_VIDEO_HEVC -> "hevc"
            MediaFormat.MIMETYPE_VIDEO_AV1 -> "av1"
            else -> throw IOException("Видеокодек пока не поддерживается")
        }
        extractor.selectTrack(index)
        val firstPtsUs = extractor.sampleTime
        require(firstPtsUs != -1L) { "В видеодорожке отсутствуют кадры" }
        retriever.setDataSource(video.path)
        val duration = retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION)?.toLongOrNull()
            ?.takeIf { it > 0 } ?: throw IOException("Не удалось определить длительность видео")
        val rotation = retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_ROTATION)
            ?.toIntOrNull() ?: 0
        val advertisedRate = runCatching { format.getNumber(MediaFormat.KEY_FRAME_RATE)?.toDouble() }
            .getOrNull()?.takeIf { it.isFinite() && it > 0 }
        val fps = advertisedRate ?: measureFrameRate(extractor, firstPtsUs, duration)
        return JSONObject()
            .put("video_file", "video.mp4")
            .put("duration_ms", duration)
            .put("width", format.getInteger(MediaFormat.KEY_WIDTH))
            .put("height", format.getInteger(MediaFormat.KEY_HEIGHT))
            .put("fps_nominal", fps)
            .put("codec", codec)
            .put("rotation_deg", rotation)
            .put("first_pts_us", firstPtsUs)
            .put("video_anchor_elapsed_realtime_ns", JSONObject.NULL)
            .put("video_anchor_utc_ms_estimate", JSONObject.NULL)
            .put("sync_method", "unavailable")
            .put("sync_uncertainty_ms", JSONObject.NULL)
    } finally {
        extractor.release()
        retriever.release()
    }
}

private fun measureFrameRate(extractor: MediaExtractor, firstPts: Long, durationMs: Long): Double {
    var samples = 1
    var lastPts = firstPts
    while (samples < 120 && extractor.advance()) {
        samples += 1
        lastPts = maxOf(lastPts, extractor.sampleTime)
    }
    return if (lastPts > firstPts) {
        (samples - 1) * 1_000_000.0 / (lastPts - firstPts)
    } else {
        samples * 1000.0 / durationMs
    }
}

private fun archiveGps(source: File): List<String> {
    if (!source.isFile) return emptyList()
    require(source.length() <= 16 * 1024L * 1024L) { "Трек GPS превышает лимит ZIP" }
    return source.useLines(Charsets.UTF_8) { lines ->
        val points = lines.drop(1).filter { it.isNotBlank() }.take(200_001).toList()
        require(points.size <= 200_000) { "Слишком много точек GPS" }
        points.sortedBy { it.substringAfter(',').substringBefore(',').toLong() }
    }
}

fun packageTrip(app: RoadVisionApp, trip: LocalTrip): Int {
    val folder = app.tripFolder(trip.id)
    val video = File(folder, "video.mp4")
    val recording = readVideo(video)
        .put("capture_started_elapsed_realtime_ns", trip.startedElapsedNs)
        .put("camera_event_started_elapsed_realtime_ns", trip.cameraStartedElapsedNs ?: JSONObject.NULL)
        .put("camera_event_finalized_elapsed_realtime_ns", trip.cameraFinalizedElapsedNs ?: JSONObject.NULL)
    val anchorNs = trip.videoAnchorElapsedNs
    val uncertaintyNs = trip.videoAnchorUncertaintyNs
    val recordedDurationNs = trip.videoRecordedDurationNs
    if (anchorNs != null && uncertaintyNs != null && recordedDurationNs != null) {
        // MP4 duration includes the last sample. Recorder reports the last sample's PTS delta.
        val durationDifferenceMs = abs(recording.getLong("duration_ms") - recordedDurationNs / 1_000_000.0)
        val durationToleranceMs = maxOf(100.0, 2_000 / recording.getDouble("fps_nominal"))
        if (durationDifferenceMs <= durationToleranceMs) {
            recording.put("video_anchor_elapsed_realtime_ns", anchorNs)
                .put("video_anchor_utc_ms_estimate", trip.startedUtcMs + (anchorNs - trip.startedElapsedNs) / 1_000_000)
                .put("sync_method", "camerax_status_estimated")
                .put("sync_uncertainty_ms", uncertaintyNs / 1_000_000.0)
        }
    }
    val points = archiveGps(File(folder, "gps.csv"))
    val metadata = JSONObject()
        .put("schema_version", "1.0")
        .put("synthetic", BuildConfig.TEST_RECORDINGS)
        .put("trip_id", trip.id)
        .put("created_at_utc", Instant.ofEpochMilli(trip.startedUtcMs).toString())
        .put("recording", recording)
        .put("device", JSONObject()
            .put("platform", "android")
            .put("model", Build.MODEL)
            .put("app_version", BuildConfig.VERSION_NAME))
        .put("gps", JSONObject()
            .put("file", "gps.csv")
            .put("coordinate_system", "WGS84")
            .put("requested_interval_ms", GPS_INTERVAL_MS)
            .put("points_count", points.size))

    val scratch = File(folder, "trip.part")
    try {
        FileOutputStream(scratch).use { file ->
            val zip = ZipOutputStream(file)
            try {
                zip.setLevel(0)
                zip.putNextEntry(ZipEntry("video.mp4"))
                video.inputStream().buffered().use { it.copyTo(zip) }
                zip.closeEntry()
                zip.putNextEntry(ZipEntry("gps.csv"))
                zip.write(("$GPS_HEADER\n" + points.joinToString(separator = "\n", postfix = if (points.isEmpty()) "" else "\n"))
                    .toByteArray(Charsets.UTF_8))
                zip.closeEntry()
                zip.putNextEntry(ZipEntry("metadata.json"))
                zip.write(metadata.toString().toByteArray(Charsets.UTF_8))
                zip.closeEntry()
                zip.finish()
                zip.flush()
                file.fd.sync()
            } finally {
                zip.close()
            }
        }
        Files.move(scratch.toPath(), app.archive(trip.id).toPath(), StandardCopyOption.ATOMIC_MOVE)
    } finally {
        scratch.delete()
    }
    return points.size
}
