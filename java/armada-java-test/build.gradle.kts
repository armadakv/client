/*
 * Copyright JAMF Software, LLC
 */

plugins {
    id("armada.library-conventions")
}

description = "JUnit Jupiter extension and Testcontainers support for testing against Armada KV."

dependencies {
    api(libs.grpc.core)
    api(libs.grpc.stub)
    api(libs.grpc.inprocess)
    api(libs.grpc.util)
    api(platform(libs.junit.bom))
    api(libs.junit.jupiter.api)
    api(libs.testcontainers.junit.jupiter)

    implementation(libs.auto.service.annotations)
    implementation(libs.bouncycastle.pkix)

    annotationProcessor(libs.auto.service)
}
