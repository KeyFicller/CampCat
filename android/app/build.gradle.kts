import java.security.MessageDigest

plugins {
    id("com.android.application") version "8.13.2"
    id("org.jetbrains.kotlin.android") version "2.2.21"
}

val openCvSdk = providers.gradleProperty("openCvAndroidSdk")
    .orElse(providers.environmentVariable("OPENCV_ANDROID_SDK"))
val jsonSource = providers.gradleProperty("campcatJsonSource")
val packSource = providers.gradleProperty("campcatPackLibrary").orNull
val modelSource = providers.gradleProperty("campcatLocalModel").orNull?.let { file(it) }
val referenceHead = providers.gradleProperty("campcatReferenceHead").orNull?.let { file(it) }
val targetModelSha256 = providers.gradleProperty("campcatTargetModelSha256").orNull
require(targetModelSha256 == null || modelSource != null && targetModelSha256.matches(Regex("[a-f0-9]{64}"))) {
    "campcatTargetModelSha256 requires a local model and its lowercase SHA-256"
}
require(referenceHead == null || modelSource != null && targetModelSha256 == null) {
    "campcatReferenceHead requires the evaluated local GGUF and cannot use the target-page protocol"
}
val referenceModelSha = "4f4bd859fbeb8e8fbed0f2ea0f320799ca9737e6ec9897004c92917604cd7b0e"
val referenceHeadSha = "118997a5f87dd55920571eacb40079020475533b4596298766608b84ad4b9ae4"
// AGP's incremental ZIP may retain the previous uncompressed GGUF when weights change.
if (modelSource != null) {
    val modelBuild = when {
        referenceHead != null -> "local-reference-${referenceHeadSha.take(12)}"
        targetModelSha256 != null -> "local-model-${targetModelSha256.take(12)}"
        else -> "local-model"
    }
    layout.buildDirectory.set(layout.projectDirectory.dir("build/$modelBuild"))
}
val stagedAssets = layout.buildDirectory.dir("generated/campcatAssets")
val llamaSource = providers.gradleProperty("campcatLlamaSource")
val modelSha256 = if (referenceHead != null) referenceModelSha else
    targetModelSha256 ?: "d2387ca2dbfee2ffabce7120d3770dadca0b293052bc2f0e138fdc940d9bc7b5"
val stagedModel = layout.buildDirectory.dir("generated/campcatModel")

fun verifyAsset(source: File, expected: String) {
    require(source.isFile) { "CampCat model asset does not exist: $source" }
    val digest = MessageDigest.getInstance("SHA-256")
    source.inputStream().use { input ->
        val buffer = ByteArray(1024 * 1024)
        while (true) {
            val count = input.read(buffer)
            if (count < 0) break
            digest.update(buffer, 0, count)
        }
    }
    val actual = digest.digest().joinToString("") { "%02x".format(it) }
    check(actual == expected) { "CampCat model asset SHA-256 mismatch for ${source.name}: $actual" }
}

val stageLocalModel by tasks.registering(Sync::class) {
    into(stagedModel)
    if (modelSource != null) {
        from(modelSource) {
            into("models")
            rename { "qwen3-1.7b-q4-k-m.gguf" }
        }
        from("licenses") { into("models/licenses") }
        inputs.property("modelSha256", modelSha256)
        doFirst { verifyAsset(modelSource, modelSha256) }
    }
    if (referenceHead != null) {
        from(referenceHead) {
            into("models")
            rename { "reference-head.bin" }
        }
        inputs.property("referenceHeadSha", referenceHeadSha)
        doFirst { verifyAsset(referenceHead, referenceHeadSha) }
    }
}

val validateSkillLibrary by tasks.registering {
    if (packSource != null) {
        val library = file(packSource)
        doLast {
            val required = mapOf(
                "sanguo.entry" to listOf("main.ccat", "golden.md", "shuaitu_label.png"),
                "sanguo.map" to listOf("main.ccat", "golden.md", "menu_wujiang.png", "renwu.png"),
                "sanguo.reports" to listOf("main.ccat", "golden.md", "title_zhanbao.png"),
                "sanguo.map-reports" to listOf("main.ccat", "reports_scroll_btn.png", "title_zhanbao.png"),
            )
            val missing = required.flatMap { (bundle, names) -> names.map { "$bundle/$it" } }
                .filterNot { library.resolve(it).isFile && library.resolve(it).length() > 0 }
            check(missing.isEmpty()) { "CampCat skill library is missing required files: ${missing.joinToString()}" }
        }
    }
}

val stageSkillLibrary by tasks.registering(Sync::class) {
    dependsOn(validateSkillLibrary)
    if (packSource != null) {
        from(file(packSource)) {
            include("sanguo.*/main.ccat", "sanguo.*/golden.md", "sanguo.*/*.png")
            include("*-close/main.ccat", "*-close/*.png")
            into("skills")
        }
    }
    into(stagedAssets)
}

android {
    namespace = "com.campcat.edge"
    compileSdk = 36
    ndkVersion = "30.0.16248370"

    defaultConfig {
        applicationId = "com.campcat.edge"
        minSdk = 30
        targetSdk = 35
        versionCode = 1
        versionName = "0.1.0"
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
        buildConfigField("String", "LOCAL_MODEL_SHA256", "\"$modelSha256\"")
        buildConfigField("boolean", "HAS_LOCAL_MODEL", (modelSource != null).toString())
        buildConfigField("boolean", "LOCAL_TARGET_ROUTING", (targetModelSha256 != null).toString())
        buildConfigField("boolean", "LOCAL_REFERENCE_ROUTING", (referenceHead != null).toString())

        ndk { abiFilters += "arm64-v8a" }
        externalNativeBuild {
            cmake {
                openCvSdk.orNull?.let {
                    arguments += "-DOpenCV_DIR=${file(it).resolve("sdk/native/jni")}"
                }
                jsonSource.orNull?.let {
                    arguments += "-DFETCHCONTENT_SOURCE_DIR_JSON=${file(it)}"
                }
                arguments += "-DCAMPCAT_LOCAL_MODEL=${if (modelSource != null) "ON" else "OFF"}"
                llamaSource.orNull?.let {
                    arguments += "-DFETCHCONTENT_SOURCE_DIR_LLAMA=${file(it)}"
                }
            }
        }
    }

    externalNativeBuild {
        cmake {
            path = file("src/main/cpp/CMakeLists.txt")
            version = "3.22.1"
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    buildFeatures { buildConfig = true }
    androidResources { noCompress += "gguf" }
    sourceSets.getByName("main").assets.srcDir(stagedAssets)
    sourceSets.getByName("main").assets.srcDir(stagedModel)
}

kotlin { jvmToolchain(17) }

tasks.named("preBuild") { dependsOn(stageSkillLibrary, stageLocalModel) }

dependencies {
    implementation("io.modelcontextprotocol:kotlin-sdk-client:0.10.0")
    implementation("io.modelcontextprotocol:kotlin-sdk-server:0.10.0")
    implementation("io.modelcontextprotocol:kotlin-sdk-testing:0.10.0")
    testImplementation("junit:junit:4.13.2")
    androidTestImplementation("androidx.test:runner:1.6.2")
    androidTestImplementation("androidx.test.ext:junit:1.2.1")
}
