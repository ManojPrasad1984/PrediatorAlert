plugins {
    id("com.android.application")
    kotlin("android")
}

android {
    namespace = "app.watchdog"
    compileSdk = 36

    defaultConfig {
        applicationId = "app.watchdog.site"
        minSdk = 26
        targetSdk = 35
        versionCode = 1
        versionName = "0.1"
        ndk { abiFilters += listOf("arm64-v8a", "armeabi-v7a") }
    }
    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.getByName("debug") // test version; a store release needs its own key
        }
        debug { ndk { abiFilters += "x86_64" } } // emulators
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlin { compilerOptions { jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17) } }
    buildFeatures { buildConfig = true }
    androidResources { noCompress += "onnx" }
}

// The models are not in the repository. See README.md.
val checkModels = tasks.register("checkModels") {
    val assets = layout.projectDirectory.dir("src/main/assets").asFile
    doLast {
        for (m in listOf("watchdog-v0.onnx", "yolo11n.onnx")) check(File(assets, m).exists()) {
            "Missing app/src/main/assets/$m: see android/README.md"
        }
    }
}
tasks.named("preBuild") { dependsOn(checkModels) }

dependencies {
    implementation(project(":core"))
    implementation("com.microsoft.onnxruntime:onnxruntime-android:1.32.0")
    implementation("androidx.core:core-ktx:1.16.0")
    implementation("androidx.lifecycle:lifecycle-service:2.9.4")
    implementation("androidx.media3:media3-exoplayer:1.8.0")
    implementation("androidx.media3:media3-exoplayer-rtsp:1.8.0")
    implementation("androidx.camera:camera-camera2:1.5.1")
    implementation("androidx.camera:camera-lifecycle:1.5.1")
}
