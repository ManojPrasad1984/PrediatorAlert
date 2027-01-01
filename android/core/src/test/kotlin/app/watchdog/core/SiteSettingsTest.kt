package app.watchdog.core

import org.json.JSONObject
import java.security.KeyFactory
import java.security.spec.MGF1ParameterSpec
import java.security.spec.X509EncodedKeySpec
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.spec.OAEPParameterSpec
import javax.crypto.spec.PSource
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertTrue

class SiteSettingsTest {
    private fun seal(k: PhoneKey, json: String): String {
        val pub = KeyFactory.getInstance("RSA").generatePublic(X509EncodedKeySpec(Base64.getDecoder().decode(k.publicKey)))
        val c = Cipher.getInstance("RSA/ECB/OAEPPadding")
        c.init(Cipher.ENCRYPT_MODE, pub, OAEPParameterSpec("SHA-256", "MGF1", MGF1ParameterSpec.SHA256, PSource.PSpecified.DEFAULT))
        return Base64.getEncoder().encodeToString(c.doFinal(json.toByteArray()))
    }

    @Test fun `only this phone opens the recorder login, and only for its own network`() {
        val k = PhoneKey.restore(PhoneKey.create().store())!!
        assertEquals(RecorderLogin("192.168.0.11", "admin", "p@ss/1", ""), k.open(seal(k, """{"host":"192.168.0.11","user":"admin","password":"p@ss/1"}""")))
        assertEquals("10.0.0.5:8554", k.open(seal(k, """{"host":"10.0.0.5:8554","user":"a","password":"b","path":"/live"}""")).host)
        assertFailsWith<IllegalArgumentException> { PhoneKey.create().open(seal(k, """{"host":"192.168.0.11"}""")) }
        for (h in listOf("8.8.8.8", "evil.example.com", "192.168.0.11@evil.com", "", "127.0.0.1")) {
            assertFailsWith<IllegalArgumentException>(h) { k.open(seal(k, JSONObject().put("host", h).put("password", "x").toString())) }
        }
    }

    /** What the browser's WebCrypto makes: WATCHDOG_BROWSER_LOGIN="stored key pair|sealed login". */
    @Test fun `opens what the owner's browser locked`() {
        val p = System.getenv("WATCHDOG_BROWSER_LOGIN").orEmpty().split('|').takeIf { it.size == 3 } ?: return
        println("browser login: " + PhoneKey(p[0], p[1]).open(p[2]).user)
    }

    @Test fun `reads settings and refuses broken ones whole`() {
        fun s(cameras: String, recorders: String = """[{"id":"r1","brand":"","login":null}]""") = SiteSettings.read(JSONObject("""{"rev":8,"recorders":$recorders,"cameras":$cameras}"""))
        val ok = s("""[{"id":"c1","recorder":"r1","channel":2,"name":"Gate","people":true,"start":1320,"end":360,"seconds":5},{"id":"c2","recorder":"","channel":0,"name":"Here","on":false}]""")
        assertEquals(8, ok.rev); assertTrue(ok.watching && ok.lock); assertEquals(null, ok.recorders[0].brand); assertEquals(null, ok.recorders[0].login)
        assertEquals(CameraSetting("c1", "r1", 2, "Gate", people = true, start = 1320, end = 360, seconds = 5), ok.cameras[0])
        assertEquals(4, ok.cameras[0].rules().size); assertEquals(ok.cameras[0], CameraSetting.read(ok.cameras[0].json()))
        for (bad in listOf("""[{"id":"c1","recorder":"r9","channel":2,"name":"x"}]""", """[{"id":"c 1","recorder":"r1","channel":2,"name":"x"}]""",
            """[{"id":"c1","recorder":"r1","channel":2,"name":"x","start":1440}]""", (1..11).joinToString(",", "[", "]") { """{"id":"c$it","recorder":"r1","channel":$it,"name":"x"}""" })) {
            assertFailsWith<IllegalArgumentException>(bad) { s(bad) }
        }
    }

    @Test fun `reports on the clock, at once on news, and fast while the owner sets up`() {
        val b = Beat()
        assertTrue(b.due(1000.0, 600, "a")); b.done(1000.0, 600, "a")
        assertFalse(b.due(1199.0, 600, "a")); assertTrue(b.due(1200.0, 600, "a")); assertTrue(b.due(1001.0, 600, "b"))
        assertFalse(b.due(1004.0, 5, "a")); assertTrue(b.due(1005.0, 5, "a")); assertTrue(b.due(900.0, 5, "a"))
    }

    @Test fun `zones are kept, and take over the people of their camera`() {
        val text = """{"id":"a","channel":0,"name":"Yard","animals":false,"people":true,"zones":[
            {"id":"z1","name":"the tank","watch":"stay","points":[[0.1,0.2],[0.5,0.2],[0.5,0.75]],"start":1320,"end":360,"seconds":20}]}"""
        val c = CameraSetting.read(JSONObject(text))
        assertEquals(Zone("z1", "the tank", Watch.STAY, listOf(Point(.1f, .2f), Point(.5f, .2f), Point(.5f, .75f)), 1320, 360, 20.0), c.zones.single())
        assertEquals(c, CameraSetting.read(JSONObject(c.json().toString())))
        assertEquals(0, c.rules().size)
        assertEquals(1, c.copy(zones = listOf(c.zones[0].copy(watch = Watch.PARKED))).rules().size)
        for (bad in listOf("[0.5,1.2]" to "[0.5,0.75]", "\"fly\"" to "\"stay\"")) assertFailsWith<IllegalArgumentException> { CameraSetting.read(JSONObject(text.replace(bad.second, bad.first))) }
    }
}
