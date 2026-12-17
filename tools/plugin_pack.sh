#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-only
# The desktop plugin's packages (docs/PLUGIN.md "Packages"), under the fixed names the release attaches:
# The bundles first: make plugin (macOS), tools/plugin_win.sh build (Windows, clang-cl), tools/plugin_linux.sh build
# (Linux, Docker); those scripts' pack step calls this one.
#   tools/plugin_pack.sh macos   [BUILD] [OUT]    OUT/bark-ep-plugin-macos.pkg and bark-ep-plugin-macos.zip
#   tools/plugin_pack.sh windows [BUILD] [OUT]    OUT/bark-ep-plugin-windows.zip
#   tools/plugin_pack.sh linux   [BUILD] [OUT]    OUT/bark-ep-plugin-linux-<x86_64|aarch64>.zip (the
#                                                 architecture of the bundle in BUILD)
# BUILD defaults to build/plugin (macOS), build/plugin-win, build/plugin-linux; OUT to build/plugin-pkg.
# Every package carries the GPL (LICENSE.txt), the source offer and THIRD-PARTY-NOTICES.txt (the licence texts of
# what the binaries contain, taken from the pinned checkouts); the macOS and Windows VST3 bundles and the macOS
# bundles carry the same two files in Contents/Resources.
#
# macOS signing. Without the variables below every bundle is signed ad hoc (codesign -s -) and the .pkg is unsigned:
# Gatekeeper then asks the user to allow the installer (System Settings > Privacy & Security > Open Anyway), and a
# copy from the zip needs `xattr -dr com.apple.quarantine`. With an Apple Developer ID (docs/PLUGIN.md "Signing"):
#   FRP_SIGN_ID="Developer ID Application: NAME (TEAMID)"    the bundles: hardened runtime + secure timestamp
#   FRP_INSTALLER_ID="Developer ID Installer: NAME (TEAMID)" the .pkg (productbuild --sign)
#   FRP_NOTARY_PROFILE=<profile>      xcrun notarytool store-credentials' keychain profile: the .pkg and the zip's
#                                     bundles are notarized and stapled
set -eu
ROOT=$(cd "$(dirname "$0")/.." && pwd)
DEPS=${FRP_DEPS_DIR:-"$ROOT/.local/plugin-deps"}
ID=io.github.areichow.bark-ep

die() { echo "plugin_pack: $*" >&2; exit 1; }

notices() {   # DIR [windows]: LICENSE.txt, SOURCE.txt, THIRD-PARTY-NOTICES.txt
    mkdir -p "$1"
    cp "$ROOT/LICENSE" "$1/LICENSE.txt"
    cat > "$1/SOURCE.txt" <<EOF
Bark-EP is free software under the GNU General Public License, version 3 only (LICENSE.txt).
Its complete source, the plugin's build files and the exact versions of every dependency (plugin/deps.lock) are at
https://github.com/areichow/bark-ep (the release's tag). The plugin is built from plugin/ (docs/PLUGIN.md).
EOF
    n=$1/THIRD-PARTY-NOTICES.txt
    {
        echo "Third-party material in the Bark-EP plugin binaries"
        echo "==================================================="
        echo
        echo "Bark-EP itself: GPL-3.0-only (LICENSE.txt). The binaries also contain the following, each under its"
        echo "own licence, reproduced below from the exact versions built (plugin/deps.lock)."
        echo
        echo "  CLAP (the plugin API headers)                 MIT         https://github.com/free-audio/clap"
        echo "  clap-wrapper (the VST3 and Audio Unit layers)  MIT         https://github.com/free-audio/clap-wrapper"
        echo "    with its copy of {fmt}                       MIT         https://github.com/fmtlib/fmt"
        echo "    and the PreSonus gain-reduction header       public domain"
        echo "  VST3 SDK                                       MIT         https://github.com/steinbergmedia/vst3sdk"
        [ "${2:-}" = macos ] &&
        echo "  AudioUnitSDK (the Audio Unit only)             Apache-2.0  https://github.com/apple/AudioUnitSDK"
        [ "${2:-}" = windows ] &&
        echo "  The Microsoft C/C++ runtime, linked statically  Microsoft's redistribution terms (no notice needed)"
        [ "${2:-}" = linux ] &&
        echo "  libstdc++ and libgcc (GCC runtime)             GPL-3.0 WITH GCC-exception-3.1"
        echo "  Inter Tight and Michroma (the window's fonts)  SIL OFL 1.1 (texts below)"
        echo
        echo "VST is a trademark of Steinberg Media Technologies GmbH. Audio Units is a trademark of Apple Inc."
        echo "Bark-EP is not made or endorsed by either company."
        sect() { echo; echo "------------------------------------------------------------------------------"; echo "$1";
                 echo "------------------------------------------------------------------------------"; echo; cat "$2"; }
        sect "CLAP" "$DEPS/clap/LICENSE"
        sect "clap-wrapper" "$DEPS/clap-wrapper/LICENSE"
        sect "{fmt} (clap-wrapper/libs/fmt; its licence, from format.h)" /dev/stdin <<'FMT'
Copyright (c) 2012 - present, Victor Zverovich and {fmt} contributors

Permission is hereby granted, free of charge, to any person obtaining
a copy of this software and associated documentation files (the
"Software"), to deal in the Software without restriction, including
without limitation the rights to use, copy, modify, merge, publish,
distribute, sublicense, and/or sell copies of the Software, and to
permit persons to whom the Software is furnished to do so, subject to
the following conditions:

The above copyright notice and this permission notice shall be
included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE
LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION
OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION
WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

--- Optional exception to the license ---

As an exception, if, as a result of your compiling your source code, portions
of this Software are embedded into a machine-executable object form of such
source code, you may redistribute such embedded portions in such object form
without including the above copyright and permission notices.
FMT
        sect "VST3 SDK" "$DEPS/vst3sdk/LICENSE.txt"
        sect "Inter Tight (the window's text)" "$ROOT/assets/fonts/OFL-InterTight.txt"
        sect "Michroma (the window's wordmark and titles)" "$ROOT/assets/fonts/OFL-Michroma.txt"
        if [ "${2:-}" = macos ]; then sect "AudioUnitSDK" "$DEPS/audiounitsdk/LICENSE.txt"; fi
    } > "$n"
    grep -q "MIT License" "$n" || die "notices: a licence text is missing"
}

macos() {
    B=${1:-$ROOT/build/plugin}/bundles; O=${2:-$ROOT/build/plugin-pkg}
    [ -d "$B/Bark-EP.component" ] || die "no bundles in $B (make plugin)"
    S=$O/_mac; rm -rf "$S"; mkdir -p "$S/Bark-EP" "$O"
    notices "$S/Bark-EP" macos
    V=$(sed -n 's/^FRP_VERSION:STRING=//p' "$B/../CMakeCache.txt"); V=${V:-0.0.0}
    for x in CLAP:clap VST3:vst3 Components:component; do
        d=${x%%:*}; e=${x#*:}
        mkdir -p "$S/Bark-EP/$d"
        ditto "$B/Bark-EP.$e" "$S/Bark-EP/$d/Bark-EP.$e"
        mkdir -p "$S/Bark-EP/$d/Bark-EP.$e/Contents/Resources"
        cp "$S/Bark-EP/LICENSE.txt" "$S/Bark-EP/THIRD-PARTY-NOTICES.txt" "$S/Bark-EP/$d/Bark-EP.$e/Contents/Resources/"
        lipo -archs "$S/Bark-EP/$d/Bark-EP.$e/Contents/MacOS/Bark-EP" | grep -q "x86_64 arm64" ||
            die "Bark-EP.$e is not universal (arm64 + x86_64)"
        if [ -n "${FRP_SIGN_ID:-}" ]; then
            codesign --force --options runtime --timestamp --sign "$FRP_SIGN_ID" "$S/Bark-EP/$d/Bark-EP.$e"
        else
            codesign --force --sign - "$S/Bark-EP/$d/Bark-EP.$e"
        fi
        codesign --verify --strict "$S/Bark-EP/$d/Bark-EP.$e"
    done
    cat > "$S/Bark-EP/INSTALL.txt" <<'EOF'
Bark-EP plugin for macOS 11 or newer (Apple silicon and Intel)

The installer (bark-ep-plugin-macos.pkg) puts the three formats into your own Library, no administrator password:
  ~/Library/Audio/Plug-Ins/CLAP/Bark-EP.clap
  ~/Library/Audio/Plug-Ins/VST3/Bark-EP.vst3
  ~/Library/Audio/Plug-Ins/Components/Bark-EP.component     (Audio Unit hosts)

By hand from this zip: copy each bundle into the folder of the same name above, then clear the download flag:
  xattr -dr com.apple.quarantine ~/Library/Audio/Plug-Ins/*/Bark-EP.*
  killall -9 AudioComponentRegistrar      (makes the Audio Unit visible at once)
and rescan in your DAW. To remove the plugin, delete the three bundles.
EOF
    rm -f "$O/bark-ep-plugin-macos.zip"
    (cd "$S" && ditto -c -k --sequesterRsrc --keepParent Bark-EP "$O/bark-ep-plugin-macos.zip")

    # the installer: one component package a format (not relocatable: Installer must not "update" a copy of the
    # bundle it finds elsewhere), a distribution that installs into the user's home only
    P=$S/pkg; mkdir -p "$P/res" "$P/au-scripts"
    printf '#!/bin/sh\nkillall -9 AudioComponentRegistrar >/dev/null 2>&1\nexit 0\n' > "$P/au-scripts/postinstall"
    chmod +x "$P/au-scripts/postinstall"
    for x in CLAP:clap VST3:vst3 Components:component; do
        d=${x%%:*}; e=${x#*:}
        mkdir -p "$P/root-$e"; ditto "$S/Bark-EP/$d/Bark-EP.$e" "$P/root-$e/Bark-EP.$e"
        pkgbuild --analyze --root "$P/root-$e" "$P/$e.plist" >/dev/null
        plutil -replace 0.BundleIsRelocatable -bool NO "$P/$e.plist"
        set -- --root "$P/root-$e" --component-plist "$P/$e.plist" --identifier "$ID.$e" --version "$V" \
            --install-location "/Library/Audio/Plug-Ins/$d"
        [ "$e" = component ] && set -- "$@" --scripts "$P/au-scripts"
        pkgbuild "$@" "$P/$e.pkg" >/dev/null
    done
    cp "$S/Bark-EP/LICENSE.txt" "$P/res/LICENSE.txt"
    cp "$S/Bark-EP/INSTALL.txt" "$P/res/README.txt"
    cat > "$P/dist.xml" <<EOF
<?xml version="1.0" encoding="utf-8"?>
<installer-gui-script minSpecVersion="2">
    <title>Bark-EP</title>
    <license file="LICENSE.txt"/>
    <readme file="README.txt"/>
    <domains enable_anywhere="false" enable_currentUserHome="true" enable_localSystem="false"/>
    <options customize="allow" require-scripts="false" hostArchitectures="arm64,x86_64"/>
    <os-version min="11.0"/>
    <choices-outline>
        <line choice="clap"/>
        <line choice="vst3"/>
        <line choice="component"/>
    </choices-outline>
    <choice id="clap" title="CLAP" description="Bark-EP.clap into ~/Library/Audio/Plug-Ins/CLAP"><pkg-ref id="$ID.clap"/></choice>
    <choice id="vst3" title="VST3" description="Bark-EP.vst3 into ~/Library/Audio/Plug-Ins/VST3"><pkg-ref id="$ID.vst3"/></choice>
    <choice id="component" title="Audio Unit" description="Bark-EP.component into ~/Library/Audio/Plug-Ins/Components"><pkg-ref id="$ID.component"/></choice>
    <pkg-ref id="$ID.clap" version="$V" onConclusion="none">clap.pkg</pkg-ref>
    <pkg-ref id="$ID.vst3" version="$V" onConclusion="none">vst3.pkg</pkg-ref>
    <pkg-ref id="$ID.component" version="$V" onConclusion="none">component.pkg</pkg-ref>
</installer-gui-script>
EOF
    set -- --distribution "$P/dist.xml" --resources "$P/res" --package-path "$P"
    [ -n "${FRP_INSTALLER_ID:-}" ] && set -- "$@" --sign "$FRP_INSTALLER_ID" --timestamp
    rm -f "$O/bark-ep-plugin-macos.pkg"
    productbuild "$@" "$O/bark-ep-plugin-macos.pkg" >/dev/null

    if [ -n "${FRP_NOTARY_PROFILE:-}" ]; then   # (needs FRP_SIGN_ID and FRP_INSTALLER_ID: Apple refuses ad-hoc code)
        [ -n "${FRP_SIGN_ID:-}" ] && [ -n "${FRP_INSTALLER_ID:-}" ] || die "notarizing needs both signing identities"
        xcrun notarytool submit "$O/bark-ep-plugin-macos.pkg" --keychain-profile "$FRP_NOTARY_PROFILE" --wait
        xcrun stapler staple "$O/bark-ep-plugin-macos.pkg"
        xcrun notarytool submit "$O/bark-ep-plugin-macos.zip" --keychain-profile "$FRP_NOTARY_PROFILE" --wait
        for x in CLAP/Bark-EP.clap VST3/Bark-EP.vst3 Components/Bark-EP.component; do
            xcrun stapler staple "$S/Bark-EP/$x"
        done
        rm -f "$O/bark-ep-plugin-macos.zip"
        (cd "$S" && ditto -c -k --sequesterRsrc --keepParent Bark-EP "$O/bark-ep-plugin-macos.zip")
    fi
    rm -rf "$S"
    ls -l "$O/bark-ep-plugin-macos.pkg" "$O/bark-ep-plugin-macos.zip"
}

windows() {
    B=${1:-$ROOT/build/plugin-win}/bundles; O=${2:-$ROOT/build/plugin-pkg}
    [ -f "$B/CLAP/Bark-EP.clap" ] && [ -f "$B/VST3/Bark-EP.vst3/Contents/x86_64-win/Bark-EP.vst3" ] ||
        die "no Windows bundles in $B (tools/plugin_win.sh build)"
    S=$O/_win; rm -rf "$S"; mkdir -p "$S/Bark-EP/CLAP" "$S/Bark-EP/VST3" "$O"
    notices "$S/Bark-EP" windows
    cp "$B/CLAP/Bark-EP.clap" "$S/Bark-EP/CLAP/"
    mkdir -p "$S/Bark-EP/VST3/Bark-EP.vst3/Contents/x86_64-win" "$S/Bark-EP/VST3/Bark-EP.vst3/Contents/Resources"
    cp "$B/VST3/Bark-EP.vst3/Contents/x86_64-win/Bark-EP.vst3" "$S/Bark-EP/VST3/Bark-EP.vst3/Contents/x86_64-win/"
    cp "$S/Bark-EP/LICENSE.txt" "$S/Bark-EP/THIRD-PARTY-NOTICES.txt" "$S/Bark-EP/VST3/Bark-EP.vst3/Contents/Resources/"
    cat > "$S/Bark-EP/INSTALL.txt" <<'EOF'
Bark-EP plugin for Windows 10 or newer (x64)

Copy the formats your DAW uses (no installer, nothing else needed):
  CLAP\Bark-EP.clap    into  C:\Program Files\Common Files\CLAP\
                       (or, for you only: %LOCALAPPDATA%\Programs\Common\CLAP\)
  VST3\Bark-EP.vst3    the whole folder, into  C:\Program Files\Common Files\VST3\
Then rescan in your DAW. To remove the plugin, delete what you copied.
The files are not code-signed: if Windows marks them as downloaded, right-click each, Properties, Unblock.
EOF
    rm -f "$O/bark-ep-plugin-windows.zip"
    (cd "$S" && cmake -E tar cf "$O/bark-ep-plugin-windows.zip" --format=zip Bark-EP)
    rm -rf "$S"
    ls -l "$O/bark-ep-plugin-windows.zip"
}

linux() {
    B=${1:-$ROOT/build/plugin-linux}/bundles; O=${2:-$ROOT/build/plugin-pkg}
    A=""
    for a in x86_64 aarch64; do if [ -f "$B/Bark-EP.vst3/Contents/$a-linux/Bark-EP.so" ]; then A=$a; fi; done
    [ -f "$B/Bark-EP.clap" ] && [ -n "$A" ] || die "no Linux bundles in $B (tools/plugin_linux.sh build)"
    S=$O/_linux; rm -rf "$S"; mkdir -p "$S/Bark-EP" "$O"
    notices "$S/Bark-EP" linux
    cp "$B/Bark-EP.clap" "$S/Bark-EP/"
    cp -R "$B/Bark-EP.vst3" "$S/Bark-EP/"
    cat > "$S/Bark-EP/INSTALL.txt" <<'EOF'
Bark-EP plugin for Linux (glibc 2.31 or newer: Ubuntu 20.04, Debian 11, Fedora 32 and later)

  cp Bark-EP.clap ~/.clap/            (or /usr/lib/clap/ for everyone)
  cp -R Bark-EP.vst3 ~/.vst3/         (or /usr/lib/vst3/ for everyone)
Then rescan in your DAW. To remove the plugin, delete what you copied.
EOF
    rm -f "$O/bark-ep-plugin-linux-$A.zip"
    (cd "$S" && cmake -E tar cf "$O/bark-ep-plugin-linux-$A.zip" --format=zip Bark-EP)
    rm -rf "$S"
    ls -l "$O/bark-ep-plugin-linux-$A.zip"
}

case ${1:-} in
macos) shift; macos "$@" ;;
windows) shift; windows "$@" ;;
linux) shift; linux "$@" ;;
*) sed -n '3,10p' "$0"; exit 2 ;;
esac
