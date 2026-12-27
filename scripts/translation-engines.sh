#!/usr/bin/env bash
# Builds the phone's translation engines into apps/mobile/android/app/src/
# main/jniLibs (gitignored): Bergamot (Firefox's) and llama.cpp's server, for
# phones (arm64-v8a) and for the hub's emulator (x86_64). They are programs
# with a library's name, because Android only runs programs from the folder it
# unpacks an app's libraries in. Needs the Android NDK, cmake, ninja and git.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SDK="${ANDROID_HOME:-$HOME/Android/Sdk}"
NDK="$SDK/ndk/28.2.13676358"
WORK="${KOTOBA_ENGINES_DIR:-$HOME/.cache/kotoba/translation-engines}"
OUT="$REPO_ROOT/apps/mobile/android/app/src/main/jniLibs"
STRIP="$NDK/toolchains/llvm/prebuilt/linux-x86_64/bin/llvm-strip"
BERGAMOT=8e68407 # DavidVentura/bergamot-translator: builds with a current NDK
LLAMA=b13729
# Bergamot's bundled PCRE2 is older than what cmake 4 accepts by itself.
export CMAKE_POLICY_VERSION_MINIMUM=3.5

mkdir -p "$WORK"
cd "$WORK"
if [ ! -d bergamot ]; then
  git clone https://github.com/DavidVentura/bergamot-translator bergamot
  git -C bergamot checkout "$BERGAMOT"
  git -C bergamot submodule update --init --recursive
fi
[ -d llama.cpp ] || git clone --depth 1 -b "$LLAMA" https://github.com/ggml-org/llama.cpp

build() { # abi, bergamot's options, llama.cpp's options
  local abi=$1 bergamot=$2 llama=$3
  local tc="-DCMAKE_TOOLCHAIN_FILE=$NDK/build/cmake/android.toolchain.cmake -DANDROID_ABI=$abi -DANDROID_PLATFORM=android-29 -DCMAKE_BUILD_TYPE=Release"
  # shellcheck disable=SC2086
  cmake -S bergamot -B "bergamot-$abi" -G Ninja $tc -DANDROID_STL=c++_static \
    -DGIT_SUBMODULE=OFF -DSSPLIT_USE_INTERNAL_PCRE2=ON -DCOMPILE_CUDA=OFF \
    -DUSE_MKL=OFF -DUSE_STATIC_LIBS=ON -DUSE_DOXYGEN=OFF $bergamot
  ninja -C "bergamot-$abi" bergamot
  # shellcheck disable=SC2086
  cmake -S llama.cpp -B "llama-$abi" -G Ninja $tc -DANDROID_STL=c++_static \
    -DBUILD_SHARED_LIBS=OFF -DGGML_NATIVE=OFF -DGGML_OPENMP=OFF \
    -DLLAMA_OPENSSL=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_UI=OFF $llama
  ninja -C "llama-$abi" llama-server
  mkdir -p "$OUT/$abi"
  "$STRIP" -o "$OUT/$abi/libkotoba_bergamot.so" "bergamot-$abi/app/bergamot"
  "$STRIP" -o "$OUT/$abi/libkotoba_llama.so" "llama-$abi/bin/llama-server"
}

# armv8.2 with dot products: every phone with the memory for Hy-MT3 has them.
build arm64-v8a "-DBUILD_ARCH=armv8-a -DANDROID_ARM_NEON=TRUE" \
  "-DGGML_CPU_ARM_ARCH=armv8.2-a+dotprod"
# The emulator's processor has AVX but no AVX2, FMA or BMI2. Ruy does the
# matrices, as on arm: without it Bergamot has nothing for them on x86_64, and
# aborts at the first sentence (it ignores -DUSE_ONNX_SGEMM).
build x86_64 "-DBUILD_ARCH=x86-64-v2 -DUSE_INTGEMM=ON -DUSE_RUY=ON -DUSE_RUY_SGEMM=ON" \
  "-DGGML_SSE42=ON -DGGML_AVX=ON -DGGML_F16C=ON -DGGML_AVX2=OFF -DGGML_FMA=OFF -DGGML_BMI2=OFF"
du -sh "$OUT"/*
