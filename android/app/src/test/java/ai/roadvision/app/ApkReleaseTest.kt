package ai.roadvision.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test
import java.io.File

class ApkReleaseTest {
    private val example = File("../../contracts/fixtures/android-update-v1.example.json").readText()

    @Test
    fun derivesApkNameFromTheVersion() {
        val release = ApkRelease.parse(example)
        assertEquals(4, release.version)
        assertEquals(12582912L, release.size)
        assertEquals("roadvision-4.apk", release.fileName)
    }

    @Test
    fun rejectsUnknownSchemaAndOutOfBoundsReleases() {
        assertThrows(IllegalArgumentException::class.java) {
            ApkRelease.parse(example.replace("\"schema\": 1", "\"schema\": 2"))
        }
        assertThrows(IllegalArgumentException::class.java) {
            ApkRelease.parse(example.replace("12582912", "134217729"))
        }
        assertThrows(IllegalArgumentException::class.java) {
            ApkRelease.parse(example.replace("0123456789abcdef", "wrong"))
        }
    }
}
