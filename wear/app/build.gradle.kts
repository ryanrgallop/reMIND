import java.io.FileInputStream
import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
}

val omiAppId = (project.findProperty("omiAppId") as String?)?.trim().takeUnless { it.isNullOrEmpty() }
    ?: "com.friend.ios.dev"

val keyPropsFile = (project.findProperty("omiKeyProperties") as String?)
    ?.trim()
    ?.takeUnless { it.isEmpty() }
    ?.let { File(it) }
    ?: rootProject.file("key.properties")

val releaseKeyProps = Properties().apply {
    if (keyPropsFile.isFile) {
        FileInputStream(keyPropsFile).use { load(it) }
    }
}

val omiVersionCode = (project.findProperty("omiVersionCode") as String?)?.trim()?.toIntOrNull() ?: 1
val omiVersionName = (project.findProperty("omiVersionName") as String?)?.trim().takeUnless { it.isNullOrEmpty() }
    ?: "0.2.0"

android {
    namespace = "dev.remind.wear"
    compileSdk = 36

    defaultConfig {
        applicationId = omiAppId
        minSdk = 30
        targetSdk = 35
        versionCode = omiVersionCode
        versionName = omiVersionName

        ndk {
            abiFilters += listOf("armeabi-v7a", "arm64-v8a")
        }
    }

    signingConfigs {
        val rawStoreFile = releaseKeyProps.getProperty("storeFile")?.trim()
        if (!rawStoreFile.isNullOrEmpty()) {
            val resolvedStoreFile = File(rawStoreFile).let { candidate ->
                if (candidate.isAbsolute) candidate else File(keyPropsFile.parentFile, rawStoreFile)
            }
            create("release") {
                storeFile = resolvedStoreFile
                storePassword = releaseKeyProps.getProperty("storePassword")
                keyAlias = releaseKeyProps.getProperty("keyAlias")
                keyPassword = releaseKeyProps.getProperty("keyPassword")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.findByName("release") ?: signingConfigs.getByName("debug")
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro",
            )
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    buildFeatures {
        compose = true
        buildConfig = true
    }

    packaging {
        resources {
            excludes += "/META-INF/{AL2.0,LGPL2.1}"
        }
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.15.0")
    implementation("androidx.fragment:fragment-ktx:1.8.6")
    implementation("androidx.activity:activity-compose:1.10.1")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.8.7")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.8.7")

    implementation(platform("androidx.compose:compose-bom:2025.02.00"))
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.material:material-icons-extended")
    implementation("androidx.wear.compose:compose-material:1.4.1")
    implementation("androidx.wear.compose:compose-foundation:1.4.1")

    implementation("androidx.wear:wear-ongoing:1.0.0")
    implementation("androidx.wear.tiles:tiles:1.4.1")
    implementation("androidx.wear.protolayout:protolayout:1.2.1")
    implementation("androidx.wear.protolayout:protolayout-material:1.2.1")
    implementation("androidx.work:work-runtime-ktx:2.10.0")
    implementation("com.google.guava:guava:33.3.1-android")

    implementation("com.google.android.gms:play-services-wearable:18.2.0")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.9.0")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-play-services:1.9.0")
    implementation("com.microsoft.onnxruntime:onnxruntime-android:1.20.0")

    testImplementation("junit:junit:4.13.2")
    testImplementation("org.json:json:20240303")
}
