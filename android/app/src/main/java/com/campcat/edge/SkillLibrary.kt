package com.campcat.edge

import android.content.Context
import java.io.File

internal object SkillLibrary {
    const val GRAPH = "sanguo"
    const val START = "sanguo.map"
    const val END = "sanguo.reports"
    const val BUNDLE = "sanguo.map-reports"
    const val REFERENCE_WIDTH = 2560
    const val REFERENCE_HEIGHT = 1440
    private const val ASSETS = "skills"

    fun isPackaged(context: Context): Boolean =
        context.assets.list("$ASSETS/$BUNDLE").orEmpty().contains("main.ccat")

    @Suppress("DEPRECATION")
    fun install(context: Context): File {
        check(isPackaged(context)) { "此安装包未附带个人战报技能包" }
        val installedAt = context.packageManager.getPackageInfo(context.packageName, 0).lastUpdateTime
        val library = File(context.filesDir, "skills/$installedAt")
        val complete = File(library, ".complete")
        if (complete.isFile) return library

        for (name in context.assets.list(ASSETS).orEmpty()) {
            val destination = File(library, name)
            check(destination.mkdirs() || destination.isDirectory)
            for (file in context.assets.list("$ASSETS/$name").orEmpty()) {
                context.assets.open("$ASSETS/$name/$file").use { input ->
                    File(destination, file).outputStream().use { output -> input.copyTo(output) }
                }
            }
        }
        complete.createNewFile()
        return library
    }
}
