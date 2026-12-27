package app.kotoba.companion

import com.google.zxing.BinaryBitmap
import com.google.zxing.DecodeHintType
import com.google.zxing.LuminanceSource
import com.google.zxing.PlanarYUVLuminanceSource
import com.google.zxing.ReaderException
import com.google.zxing.common.HybridBinarizer
import com.google.zxing.qrcode.QRCodeReader

/** Finds a QR code in a camera picture, with ZXing: all on the phone. */
class QrReader {
    private val reader = QRCodeReader()
    private var inverted = false

    /**
     * The text of the QR code in a picture of [width] x [height], given as
     * brightness values with [rowStride] bytes a row; null when there is none.
     * Which way up it is doesn't matter. Every other picture is read as light
     * on dark, for a browser or screen that turns colours around.
     */
    fun read(luma: ByteArray, rowStride: Int, width: Int, height: Int): String? {
        // Never read past the end: the last row may be shorter than a stride.
        if (luma.size < width) return null
        val rows = minOf(height, (luma.size - width) / rowStride + 1)
        var picture: LuminanceSource =
            PlanarYUVLuminanceSource(luma, rowStride, rows, 0, 0, width, rows, false)
        if (inverted) picture = picture.invert()
        inverted = !inverted
        return try {
            reader.decode(BinaryBitmap(HybridBinarizer(picture)), HINTS).text
        } catch (_: ReaderException) {
            null
        } finally {
            reader.reset()
        }
    }

    private companion object {
        val HINTS = mapOf(DecodeHintType.TRY_HARDER to true)
    }
}
