/*
 * Copyright JAMF Software, LLC
 */

plugins {
    id("armada.library-conventions")
}

description = "Armada KV client for the JVM."

sourceSets {
    test {
        resources.srcDir("../../conformance/fixtures")
    }
}

// The black-box suites read these, so changing them must rerun the tests instead of reusing a cached result.
tasks.test {
    inputs.property("armadaBlackbox", providers.environmentVariable("ARMADA_BLACKBOX").orElse(""))
    inputs.property("armadaImage", providers.environmentVariable("ARMADA_IMAGE").orElse(""))
    inputs.property("armadaImagePlatform", providers.environmentVariable("ARMADA_IMAGE_PLATFORM").orElse(""))
}

dependencies {
    api(project(":armada-java-grpc"))
    api(libs.protobuf.java)
    api(libs.grpc.core)
    api(libs.grpc.stub)
    api(libs.grpc.netty.shaded)
    api(libs.sslcontext.kickstart)

    implementation(libs.slf4j.api)
    implementation(libs.snappy.java)
    implementation(libs.sslcontext.kickstart.netty)
    implementation(libs.sslcontext.kickstart.pem)
    implementation(libs.failsafe)
    implementation(libs.auto.service.annotations)

    annotationProcessor(libs.auto.service)

    testImplementation(platform(libs.junit.bom))
    testImplementation(libs.assertj.core)
    testImplementation(libs.jackson.databind)
    testImplementation(libs.grpc.inprocess)
    testImplementation(libs.grpc.testing)
    testImplementation(libs.junit.jupiter.migrationsupport)
    testImplementation(project(":armada-java-test"))
}
