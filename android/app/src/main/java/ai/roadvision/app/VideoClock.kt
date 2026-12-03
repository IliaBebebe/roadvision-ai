package ai.roadvision.app

import kotlin.math.abs

private const val CLOCK_TOLERANCE_NS = 20_000_000L
private const val MAX_ANCHOR_UNCERTAINTY_NS = 500_000_000L

internal data class VideoAnchor(val elapsedNs: Long, val uncertaintyNs: Long)

internal class VideoClock(private val requestedNs: Long, private val requestedUptimeNs: Long) {
    private var latestFirstFrameNs = Long.MAX_VALUE
    private var inconsistent = false

    fun observe(callbackNs: Long, recordedDurationNs: Long) {
        if (recordedDurationNs <= 0L) return
        // With no audio or pauses, CameraX 1.5.2 reports the PTS delta after writing each video sample.
        // The observed callback can be late. It only gives an upper bound on the first frame's time.
        val latestNs = callbackNs - recordedDurationNs
        if (latestNs < requestedNs - CLOCK_TOLERANCE_NS) inconsistent = true
        latestFirstFrameNs = minOf(latestFirstFrameNs, latestNs)
    }

    fun estimate(finalizedNs: Long, finalizedUptimeNs: Long): VideoAnchor? {
        if (inconsistent || latestFirstFrameNs == Long.MAX_VALUE) return null
        // Elapsed realtime includes suspend time. CameraX encodes on an uptime clock.
        val clockShiftNs = (finalizedNs - requestedNs) - (finalizedUptimeNs - requestedUptimeNs)
        if (abs(clockShiftNs) > CLOCK_TOLERANCE_NS) return null
        val earliestNs = (requestedNs - CLOCK_TOLERANCE_NS).coerceAtLeast(0L)
        val latestNs = latestFirstFrameNs + CLOCK_TOLERANCE_NS
        val uncertaintyNs = (latestNs - earliestNs + 1L) / 2
        if (uncertaintyNs > MAX_ANCHOR_UNCERTAINTY_NS) return null
        return VideoAnchor(earliestNs + uncertaintyNs, uncertaintyNs)
    }
}
