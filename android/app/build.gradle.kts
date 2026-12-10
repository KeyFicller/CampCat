plugins {
    id("com.android.application") version "8.13.2"
    id("org.jetbrains.kotlin.android") version "2.2.21"
}

val openCvSdk = providers.gradleProperty("openCvAndroidSdk")
    .orElse(providers.environmentVariable("OPENCV_ANDROID_SDK"))
val jsonSource = providers.gradleProperty("campcatJsonSource")
val packSource = providers.gradleProperty("campcatPackLibrary").orNull
val stagedAssets = layout.buildDirectory.dir("generated/campcatAssets")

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

        ndk { abiFilters += "arm64-v8a" }
        externalNativeBuild {
            cmake {
                openCvSdk.orNull?.let {
                    arguments += "-DOpenCV_DIR=${file(it).resolve("sdk/native/jni")}"
                }
                jsonSource.orNull?.let {
                    arguments += "-DFETCHCONTENT_SOURCE_DIR_JSON=${file(it)}"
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
    sourceSets.getByName("main").assets.srcDir(stagedAssets)
}

kotlin { jvmToolchain(17) }

tasks.named("preBuild") { dependsOn(stageSkillLibrary) }

dependencies {
    implementation("io.modelcontextprotocol:kotlin-sdk-client:0.10.0")
    implementation("io.modelcontextprotocol:kotlin-sdk-server:0.10.0")
    implementation("io.modelcontextprotocol:kotlin-sdk-testing:0.10.0")
    testImplementation("junit:junit:4.13.2")
    androidTestImplementation("androidx.test:runner:1.6.2")
    androidTestImplementation("androidx.test.ext:junit:1.2.1")
}
