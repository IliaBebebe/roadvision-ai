package ai.roadvision.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class VideoClockTest {
    @Test
    fun usesTightestBoundAfterFramesHaveBeenWritten() {
        val clock = VideoClock(10_000_000_000L, 9_000_000_000L)
        clock.observe(10_150_000_000L, 0L)
        clock.observe(10_350_000_000L, 30_000_000L)
        clock.observe(11_130_000_000L, 1_000_000_000L)
        clock.observe(12_600_000_000L, 2_000_000_000L)

        assertEquals(VideoAnchor(10_065_000_000L, 85_000_000L), clock.estimate(13_000_000_000L, 12_000_000_000L))
    }

    @Test
    fun rejectsMissingOrUncertainTiming() {
        val clock = VideoClock(10_000_000_000L, 9_000_000_000L)
        clock.observe(10_050_000_000L, 0L)
        assertNull(clock.estimate(11_000_000_000L, 10_000_000_000L))

        clock.observe(11_200_000_000L, 100_000_000L)
        assertNull(clock.estimate(12_000_000_000L, 11_000_000_000L))
    }

    @Test
    fun rejectsSuspendAndImpossibleFrameTimes() {
        val clock = VideoClock(10_000_000_000L, 9_000_000_000L)
        clock.observe(10_550_000_000L, 400_000_000L)
        assertNull(clock.estimate(11_000_000_000L, 9_900_000_000L))

        clock.observe(10_700_000_000L, 800_000_000L)
        assertNull(clock.estimate(11_000_000_000L, 10_000_000_000L))
    }
}
