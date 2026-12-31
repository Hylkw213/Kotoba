package app.kotoba.companion

import android.content.ContentProvider
import android.content.ContentValues
import android.content.Context
import android.database.Cursor
import android.net.Uri
import android.os.ParcelFileDescriptor
import java.io.File
import java.io.FileNotFoundException

/**
 * Lets Android's installer read an update the app downloaded (ADR 0059): only
 * the .apk files in the cache's `kotoba_update` folder (lib/state/update_checker.dart).
 * Not exported: only an app that was handed an address can read it.
 */
class UpdateProvider : ContentProvider() {
    override fun onCreate() = true

    override fun openFile(uri: Uri, mode: String): ParcelFileDescriptor {
        if (mode != "r") throw FileNotFoundException("read-only")
        val ctx = context ?: throw FileNotFoundException()
        val dir = File(ctx.cacheDir, "kotoba_update").canonicalFile
        val f = File(dir, uri.lastPathSegment ?: throw FileNotFoundException()).canonicalFile
        if (f.parentFile != dir || f.extension != "apk" || !f.isFile) throw FileNotFoundException()
        return ParcelFileDescriptor.open(f, ParcelFileDescriptor.MODE_READ_ONLY)
    }

    override fun getType(uri: Uri): String? = APK
    override fun query(uri: Uri, p: Array<String>?, s: String?, a: Array<String>?, o: String?): Cursor? = null
    override fun insert(uri: Uri, values: ContentValues?): Uri? = null
    override fun delete(uri: Uri, s: String?, a: Array<String>?) = 0
    override fun update(uri: Uri, v: ContentValues?, s: String?, a: Array<String>?) = 0

    companion object {
        const val APK = "application/vnd.android.package-archive"

        fun uriFor(ctx: Context, apk: File): Uri =
            Uri.Builder().scheme("content").authority("${ctx.packageName}.update").appendPath(apk.name).build()
    }
}
