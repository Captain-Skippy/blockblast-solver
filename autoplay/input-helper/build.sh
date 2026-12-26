#!/bin/sh
# Rebuild block-blast-input2.dex from BlockBlastInput.java.
# Needs a JDK (javac, java), Android's android.jar (any API 26+ platform) and d8 (from the
# Android SDK build-tools, or the r8 jar). Usage: ANDROID_JAR=... R8_JAR=... ./build.sh
set -eu
cd "$(dirname "$0")"
: "${ANDROID_JAR:?set ANDROID_JAR to an Android platform android.jar}"
: "${R8_JAR:?set R8_JAR to r8.jar (contains d8)}"
tmp=$(mktemp -d)
javac --release 8 -cp "$ANDROID_JAR" -d "$tmp/classes" BlockBlastInput.java
mkdir "$tmp/out"
java -cp "$R8_JAR" com.android.tools.r8.D8 --release --min-api 26 --lib "$ANDROID_JAR" --output "$tmp/out" "$tmp"/classes/*.class
cp "$tmp/out/classes.dex" block-blast-input2.dex
rm -r "$tmp"
echo "built block-blast-input2.dex"
