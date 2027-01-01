// Everything that decides whether to raise an alert, with no Android in it,
// so it can be tested on any computer against the Python version.
plugins {
    kotlin("jvm")
}

kotlin { jvmToolchain(21) }

tasks.withType<org.jetbrains.kotlin.gradle.tasks.KotlinCompile>().configureEach {
    compilerOptions.jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17)
}
tasks.withType<JavaCompile>().configureEach {
    sourceCompatibility = "17"
    targetCompatibility = "17"
}

dependencies {
    // The Android and desktop builds of ONNX Runtime share the same classes.
    compileOnly("com.microsoft.onnxruntime:onnxruntime:1.32.0")
    testImplementation("com.microsoft.onnxruntime:onnxruntime:1.32.0")
    // Android has org.json built in; the desktop tests need it from here.
    compileOnly("org.json:json:20250517")
    testImplementation("org.json:json:20250517")
    testImplementation(kotlin("test"))
}

tasks.test {
    useJUnitPlatform()
    // Optional: folder with models/ and photos/ and ref.json (see android/README.md)
    environment("WATCHDOG_PARITY_DIR", System.getenv("WATCHDOG_PARITY_DIR") ?: "")
    environment("WATCHDOG_SERVER_TEST", System.getenv("WATCHDOG_SERVER_TEST") ?: "")
    environment("WATCHDOG_RTSP_TEST", System.getenv("WATCHDOG_RTSP_TEST") ?: "")
    environment("WATCHDOG_BROWSER_LOGIN", System.getenv("WATCHDOG_BROWSER_LOGIN") ?: "")
    environment("WATCHDOG_FIND_TEST", System.getenv("WATCHDOG_FIND_TEST") ?: "")
    testLogging { showStandardStreams = true; events("failed", "skipped") }
}
