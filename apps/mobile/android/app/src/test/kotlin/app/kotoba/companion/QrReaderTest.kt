package app.kotoba.companion

import com.google.zxing.BarcodeFormat
import com.google.zxing.qrcode.QRCodeWriter
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class QrReaderTest {
    private val link = "kotoba-pair:?v=2&id=" + "a1".repeat(16) + "&fp=" + "0f".repeat(32) +
        "&t=" + "Zz9".repeat(14) + "&name=Study%20PC"
    private val width = 1280
    private val height = 720
    private val stride = 1344 // cameras pad their rows

    /** The code in the middle of a grey picture; the last row isn't padded. */
    private fun picture(dark: Int = 30, light: Int = 220, turned: Boolean = false): ByteArray {
        val size = 420
        val code = QRCodeWriter().encode(link, BarcodeFormat.QR_CODE, size, size)
        val out = ByteArray(stride * (height - 1) + width) { 128.toByte() }
        for (y in 0 until size) for (x in 0 until size) {
            val on = if (turned) code.get(y, size - 1 - x) else code.get(x, y)
            out[(y + 150) * stride + x + 430] = (if (on) dark else light).toByte()
        }
        return out
    }

    @Test fun `reads the pairing link`() =
        assertEquals(link, QrReader().read(picture(), stride, width, height))

    @Test fun `also in a phone held upright`() =
        assertEquals(link, QrReader().read(picture(turned = true), stride, width, height))

    @Test fun `light on dark by the second picture`() {
        val r = QrReader()
        val p = picture(dark = 220, light = 30)
        r.read(p, stride, width, height)
        assertEquals(link, r.read(p, stride, width, height))
    }

    @Test fun `nothing in an empty or cut-off picture`() {
        val r = QrReader()
        assertNull(r.read(ByteArray(stride * height), stride, width, height))
        assertNull(r.read(ByteArray(10), stride, width, height))
    }
}
