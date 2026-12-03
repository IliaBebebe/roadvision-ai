package ai.roadvision.app

import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.net.Proxy
import java.security.MessageDigest
import java.util.UUID

class UploadClientTest {
    @get:Rule
    val temp = TemporaryFolder()

    @Test
    fun resumesOnlyMissingChunksAndChecksReceipt() = runBlocking {
        val id = UUID.randomUUID().toString()
        val upload = UUID.randomUUID().toString()
        val file = temp.newFile("trip_$id.zip").apply { writeText("abcdefghij") }
        MockWebServer().use { server ->
            server.enqueue(MockResponse().setBody(
                """{"upload_id":"$upload","chunk_size_bytes":4,"missing_chunk_indices":[1,2]}"""
            ))
            server.enqueue(MockResponse().setBody("{}"))
            server.enqueue(MockResponse().setBody("{}"))
            server.enqueue(MockResponse().setBody("""{"trip_id":"$id","status":"QUEUED"}"""))
            val progress = mutableListOf<Int>()
            val client = OkHttpClient.Builder().proxy(Proxy.NO_PROXY).build()
            UploadClient(client, server.url("/"), "test-token").upload(id, file) { progress += it }

            val open = server.takeRequest()
            assertEquals("/api/v1/uploads", open.path)
            assertEquals("Bearer test-token", open.getHeader("Authorization"))
            val descriptor = JSONObject(open.body.readUtf8())
            val expectedDigest = MessageDigest.getInstance("SHA-256")
                .digest(file.readBytes()).joinToString("") { "%02x".format(it) }
            assertEquals(expectedDigest, descriptor.getString("sha256"))
            assertEquals("1.0", descriptor.getString("schema_version"))
            assertEquals(10, descriptor.getInt("total_size"))

            val middle = server.takeRequest()
            assertEquals("/api/v1/uploads/$upload/chunks/1", middle.path)
            assertEquals("application/octet-stream", middle.getHeader("Content-Type"))
            assertEquals("efgh", middle.body.readUtf8())
            val last = server.takeRequest()
            assertEquals("/api/v1/uploads/$upload/chunks/2", last.path)
            assertEquals("ij", last.body.readUtf8())
            assertEquals("/api/v1/uploads/$upload/complete", server.takeRequest().path)
            assertEquals(listOf(40, 80, 100), progress)
        }
    }

    @Test
    fun onlyDebugAllowsPlainHttp() {
        assertNull(parseServerAddress("http://10.0.2.2:8000", allowHttp = false))
        assertNotNull(parseServerAddress("http://10.0.2.2:8000", allowHttp = true))
        assertNotNull(parseServerAddress("https://roadvision.example", allowHttp = false))
        assertNull(parseServerAddress("https://user@roadvision.example", allowHttp = false))
    }
}
