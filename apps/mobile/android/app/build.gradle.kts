import java.util.Properties

plugins {
    id("com.android.application")
    // The Flutter Gradle Plugin must be applied after the Android and Kotlin Gradle plugins.
    id("dev.flutter.flutter-gradle-plugin")
}

// Release signing key. Android only installs an update over an existing
// install when both are signed with the same key, so every APK anyone
// installs must come from this one key (see apps/mobile/README.md,
// "Signing"). It comes from, in order:
//   1. env vars KOTOBA_KEYSTORE (path), KOTOBA_KEYSTORE_PASSWORD,
//      KOTOBA_KEY_ALIAS, KOTOBA_KEY_PASSWORD, or
//   2. android/key.properties (gitignored): storeFile, storePassword,
//      keyAlias, keyPassword.
// With neither, a release build is signed with the debug key so
// `flutter run --release` still works, and the build says so loudly; such
// an APK must never be handed to anyone. KOTOBA_REQUIRE_RELEASE_KEY=1
// turns that fallback into an error. CI builds with that debug signature on
// purpose and replaces it in a job of its own (package.yml, ADR 60).
val keyProps = Properties().apply {
    val f = rootProject.file("key.properties")
    if (f.exists()) f.inputStream().use { load(it) }
}
fun signingValue(env: String, prop: String): String? =
    System.getenv(env)?.takeIf { it.isNotEmpty() } ?: keyProps.getProperty(prop)
val releaseStoreFile = signingValue("KOTOBA_KEYSTORE", "storeFile")
val hasReleaseKey = releaseStoreFile != null
if (!hasReleaseKey && System.getenv("KOTOBA_REQUIRE_RELEASE_KEY") == "1") {
    throw GradleException(
        "KOTOBA_REQUIRE_RELEASE_KEY=1 but no release key: set KOTOBA_KEYSTORE* or android/key.properties"
    )
}

android {
    namespace = "app.kotoba.companion"
    compileSdk = flutter.compileSdkVersion
    ndkVersion = flutter.ndkVersion

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    defaultConfig {
        applicationId = "app.kotoba.companion"
        minSdk = 29
        targetSdk = flutter.targetSdkVersion
        versionCode = flutter.versionCode
        versionName = flutter.versionName
        // The maintainer's worktree hub installs each worktree's build as
        // its own app next to the others on its emulator, e.g.
        // app.kotoba.companion.hub_dev, so they keep their own data. Unset
        // in every other build. The Dart side is told the same id through
        // --dart-define=KOTOBA_APP_ID (lib/player/cover_art.dart).
        System.getenv("KOTOBA_APP_ID_SUFFIX")?.takeIf { it.isNotEmpty() }?.let { applicationIdSuffix = it }
        // Its name in the launcher, e.g. "Kotoba dev" (the hub sets it).
        manifestPlaceholders["appLabel"] = System.getenv("KOTOBA_APP_LABEL")?.takeIf { it.isNotEmpty() } ?: "Kotoba"
    }

    signingConfigs {
        if (hasReleaseKey) {
            create("release") {
                // Relative paths resolve against android/app/ (Gradle's
                // file()); prefer an absolute path.
                storeFile = file(releaseStoreFile!!)
                storePassword = signingValue("KOTOBA_KEYSTORE_PASSWORD", "storePassword")
                keyAlias = signingValue("KOTOBA_KEY_ALIAS", "keyAlias")
                keyPassword = signingValue("KOTOBA_KEY_PASSWORD", "keyPassword")
            }
        }
    }

    buildTypes {
        release {
            signingConfig = if (hasReleaseKey) {
                signingConfigs.getByName("release")
            } else {
                logger.warn(
                    "WARNING: no release key (KOTOBA_KEYSTORE / android/key.properties), so " +
                        "release builds are signed with the DEBUG key. Do not distribute them."
                )
                signingConfigs.getByName("debug")
            }
        }
    }
}

kotlin {
    compilerOptions {
        jvmTarget = org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17
    }
}

flutter {
    source = "../.."
}

dependencies {
    // MediaSessionCompat for KotobaMediaKeys.java: the same version
    // audio_service uses (its own dependency isn't visible here).
    compileOnly("androidx.media:media:1.7.0")
    // The pairing code's scanner (QrScanner.kt).
    val camerax = "1.6.1"
    implementation("androidx.camera:camera-camera2:$camerax")
    implementation("androidx.camera:camera-lifecycle:$camerax")
    implementation("androidx.camera:camera-view:$camerax")
    implementation("com.google.zxing:core:3.6.0")
    testImplementation("junit:junit:4.13.2")
}
