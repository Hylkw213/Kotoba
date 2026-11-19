package app.kotoba.companion

import android.content.ContentProvider
import android.content.ContentValues
import android.database.Cursor
import android.net.Uri
import android.os.ParcelFileDescriptor
import java.io.File
import java.io.FileNotFoundException

/**
 * Read-only access to book covers for other apps (the system media controls
 * and lock screen read the media item's artwork URI themselves, and app-specific
 * external storage is closed to them on Android 11+). Serves only files inside
 * a `covers` or `art` folder under this app's own storage roots.
 */
class CoverProvider : ContentProvider() {
    override fun onCreate() = true

    override fun openFile(uri: Uri, mode: String): ParcelFileDescriptor {
        if (mode != "r") throw FileNotFoundException("read-only")
        val ctx = context ?: throw FileNotFoundException()
        val path = uri.path ?: throw FileNotFoundException()
        val f = File(path).canonicalFile
        val roots = listOfNotNull(ctx.getExternalFilesDir(null), ctx.filesDir, ctx.cacheDir)
            .map { it.canonicalFile }
        val dir = f.parentFile
        val ok = dir != null &&
            (dir.name == "covers" || dir.name == "art") &&
            roots.any { dir.parentFile == it } &&
            f.isFile
        if (!ok) throw FileNotFoundException()
        return ParcelFileDescriptor.open(f, ParcelFileDescriptor.MODE_READ_ONLY)
    }

    override fun getType(uri: Uri): String? = "image/*"
    override fun query(uri: Uri, p: Array<String>?, s: String?, a: Array<String>?, o: String?): Cursor? = null
    override fun insert(uri: Uri, values: ContentValues?): Uri? = null
    override fun delete(uri: Uri, s: String?, a: Array<String>?) = 0
    override fun update(uri: Uri, v: ContentValues?, s: String?, a: Array<String>?) = 0
}
