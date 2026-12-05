#!/usr/bin/env bash
# 构建 LightDM-Based Kiosk Runtime Framework（包名 kiosk-suite）的 deb 与源码包。
#
# 用法：
#   ./build-deb.sh              # 构建 dist/kiosk-suite_1.0.0_amd64.deb
#   ./build-deb.sh --verify     # 构建后执行结构核验与无头自检
#
# 依赖：dpkg-deb（统信/Ubuntu 自带）、python3、sha256sum
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
VERSION="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$ROOT/src/kiosk/__init__.py" | head -n 1)"
[ -n "$VERSION" ] || VERSION="2.0.0"
ARCH="amd64"
PKG="kiosk-suite"
BUILD="$ROOT/build"
DIST="$ROOT/dist"
PKGROOT="$BUILD/pkgroot"
DEB="$DIST/${PKG}_${VERSION}_${ARCH}.deb"

log() { printf '\033[1;34m[build]\033[0m %s\n' "$*"; }
die() { printf '\033[1;31m[build] %s\033[0m\n' "$*" >&2; exit 1; }

command -v dpkg-deb >/dev/null || die "缺少 dpkg-deb，请先安装 dpkg"
command -v python3  >/dev/null || die "缺少 python3"

# ---------------- 1. 语法校验 ----------------
log "Python 语法校验"
python3 -m compileall -q "$ROOT/src/kiosk" || die "Python 语法校验失败"
# compileall 只是语法检查，产物不应留在源码树里（否则会被打进源码包）
find "$ROOT/src" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
if command -v node >/dev/null; then
    log "前端 JS 语法校验"
    node --check "$ROOT/src/kiosk/frontend/app.js" || die "app.js 语法错误"
else
    log "跳过 node 校验（未安装 node）"
fi

# ---------------- 2. 组装包根 ----------------
log "清理并组装包根 $PKGROOT"
rm -rf "$BUILD"
mkdir -p "$DIST" \
         "$PKGROOT/DEBIAN" \
         "$PKGROOT/usr/lib/python3/dist-packages" \
         "$PKGROOT/usr/share/kiosk-ui" \
         "$PKGROOT/usr/bin" \
         "$PKGROOT/usr/sbin" \
         "$PKGROOT/usr/lib/kiosk" \
         "$PKGROOT/usr/lib/kiosk/extensions" \
         "$PKGROOT/usr/share/doc/$PKG"

# 2.1 Python 包
cp -a "$ROOT/src/kiosk" "$PKGROOT/usr/lib/python3/dist-packages/"
# 前端单独装到 /usr/share/kiosk-ui，不在 Python 包里重复一份
rm -rf "$PKGROOT/usr/lib/python3/dist-packages/kiosk/frontend"
find "$PKGROOT/usr/lib/python3/dist-packages" -name '__pycache__' -type d -prune -exec rm -rf {} +
find "$PKGROOT/usr/lib/python3/dist-packages" -name '*.pyc' -delete

# 2.2 前端
install -m 0644 "$ROOT/src/kiosk/frontend/index.html" "$PKGROOT/usr/share/kiosk-ui/"
install -m 0644 "$ROOT/src/kiosk/frontend/style.css"  "$PKGROOT/usr/share/kiosk-ui/"
install -m 0644 "$ROOT/src/kiosk/frontend/app.js"     "$PKGROOT/usr/share/kiosk-ui/"

# 2.3 配置与系统集成文件
cp -a "$ROOT/packaging/etc" "$PKGROOT/"
cp -a "$ROOT/packaging/usr" "$PKGROOT/"
cp -a "$ROOT/packaging/DEBIAN/." "$PKGROOT/DEBIAN/"

# 2.3.1 Client / Server 扩展示例（业务方可直接替换）
cp -a "$ROOT/extensions/." "$PKGROOT/usr/lib/kiosk/extensions/"
find "$PKGROOT/usr/lib/kiosk/extensions" -name '__pycache__' -type d -prune -exec rm -rf {} +

# 2.4 文档（含许可与第三方组件声明）
# README 里的 docs/xxx.md 相对链接在安装后也要能打开，因此把 docs 目录一并装入。
install -m 0644 "$ROOT/README.md"          "$PKGROOT/usr/share/doc/$PKG/README.md"
install -m 0644 "$ROOT/docs/INSTALL.md"     "$PKGROOT/usr/share/doc/$PKG/INSTALL.md"
install -m 0644 "$ROOT/docs/DEVELOPMENT.md" "$PKGROOT/usr/share/doc/$PKG/DEVELOPMENT.md"
install -d -m 0755 "$PKGROOT/usr/share/doc/$PKG/docs"
cp -a "$ROOT/docs/." "$PKGROOT/usr/share/doc/$PKG/docs/"
install -m 0644 "$ROOT/LICENSE"            "$PKGROOT/usr/share/doc/$PKG/LICENSE"
install -m 0644 "$ROOT/licenses/LGPL-2.1.txt" \
                "$PKGROOT/usr/share/doc/$PKG/LGPL-2.1.txt"
install -m 0644 "$ROOT/THIRD-PARTY-NOTICES.md" \
                "$PKGROOT/usr/share/doc/$PKG/THIRD-PARTY-NOTICES.md"
cat > "$PKGROOT/usr/share/doc/$PKG/copyright" <<'EOF'
Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
Upstream-Name: kiosk-suite
Source: https://github.com/LukeIsNull/UOS-Kiosk-Mode

Files: *
Copyright: 2026 Kiosk Deployment Team <kiosk@example.org>
License: Apache-2.0
 Licensed under the Apache License, Version 2.0 (the "License");
 you may not use this file except in compliance with the License.
 You may obtain a copy of the License at
 .
     http://www.apache.org/licenses/LICENSE-2.0
 .
 Unless required by applicable law or agreed to in writing, software
 distributed under the License is distributed on an "AS IS" BASIS,
 WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 See the License for the specific language governing permissions and
 limitations under the License.
 .
 On Debian systems the full text can be found in
 /usr/share/common-licenses/Apache-2.0.

Files: usr/lib/kiosk/zinnia/libzinnia.so.0
Copyright: 2008 Taku Kudo <taku@chasen.org>
Comment: 取自 Debian 包 libzinnia0（0.06-6），上游 http://zinnia.sourceforge.net/
License: BSD-3-Clause
 Redistribution and use in source and binary forms, with or without
 modification, are permitted provided that the following conditions are met:
 .
 1. Redistributions of source code must retain the above copyright notice,
    this list of conditions and the following disclaimer.
 2. Redistributions in binary form must reproduce the above copyright notice,
    this list of conditions and the following disclaimer in the documentation
    and/or other materials provided with the distribution.
 3. Neither the name of Taku Kudo nor the names of its contributors may be
    used to endorse or promote products derived from this software without
    specific prior written permission.
 .
 THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
 AND ANY EXPRESS OR IMPLIED WARRANTIES ARE DISCLAIMED. 详见
 /usr/share/doc/kiosk-suite/THIRD-PARTY-NOTICES.md 的完整条文。

Files: usr/lib/kiosk/zinnia/handwriting-zh_CN.model
Copyright: 2009 Mathieu Blondel
Comment: 取自 Debian 包 tegaki-zinnia-simplified-chinese（0.3-3）。
 该模型为独立数据文件，不链接进任何可执行文件，可直接替换为其它同格式模型；
 源包可通过 "apt-get source tegaki-zinnia-simplified-chinese" 获取。
License: LGPL-2.1+
 This file is licensed under the LGPL-2.1 or any later version.
 .
 On Debian systems the full text of the LGPL-2.1 can be found in
 /usr/share/common-licenses/LGPL-2.1 and in
 /usr/share/doc/kiosk-suite/LGPL-2.1.txt.
EOF

# 2.5 前端完整性清单（安装后由程序启动时比对）
log "生成前端 sha256 清单"
( cd "$PKGROOT/usr/share/kiosk-ui" && sha256sum index.html style.css app.js > "$PKGROOT/etc/kiosk/security.sha256" )
chmod 0644 "$PKGROOT/etc/kiosk/security.sha256"

# 2.6 变更日志（lintian: no-changelog）
CHANGELOG="$PKGROOT/usr/share/doc/$PKG"
{
    printf '%s (%s) stable; urgency=medium\n\n' "$PKG" "$VERSION"
    printf '  * 登录前公众服务终端（LightDM 钩子、受控前端通道、外设探测）。\n'
    printf '  * 安装后不自动启用，需管理员执行 kioskctl enable。\n\n'
    printf ' -- Kiosk Deployment Team <kiosk@example.org>  %s\n' "$(date -R)"
} > "$CHANGELOG/changelog"
gzip -9n "$CHANGELOG/changelog"
mv "$CHANGELOG/changelog.gz" "$CHANGELOG/changelog.Debian.gz"

# 2.7 md5sums（供 dpkg -V 事后校验；conffiles 在 /etc，天然被排除）
( cd "$PKGROOT" && find usr -type f -exec md5sum {} + | sort -k2 > DEBIAN/md5sums )

# ---------------- 3. 权限收敛 ----------------
find "$PKGROOT" -type d -exec chmod 0755 {} +
find "$PKGROOT" -type f -exec chmod 0644 {} +
chmod 0755 "$PKGROOT/usr/bin/kiosk-run" \
           "$PKGROOT/usr/bin/kiosk-preflight" \
           "$PKGROOT/usr/sbin/kioskctl" \
           "$PKGROOT/usr/lib/kiosk/kiosk-session.sh"
chmod 0755 "$PKGROOT/DEBIAN/postinst" "$PKGROOT/DEBIAN/prerm" "$PKGROOT/DEBIAN/postrm"
chmod 0644 "$PKGROOT/DEBIAN/control" "$PKGROOT/DEBIAN/conffiles"

# 说明：.example 文件保持只读，避免被误改成实际生效配置
find "$PKGROOT/etc" -name '*.example' -exec chmod 0644 {} +

# ---------------- 3.1 元数据收敛 ----------------
# 版本号与 Installed-Size 都不能手写常量（会随源码/内容漂移）
sed -i "s/^Version:.*/Version: $VERSION/" "$PKGROOT/DEBIAN/control"
# Installed-Size 是 apt 估算磁盘占用的依据
INSTALLED_KB=$(du -sk --exclude=DEBIAN "$PKGROOT" | cut -f1)
sed -i "s/^Installed-Size:.*/Installed-Size: $INSTALLED_KB/" "$PKGROOT/DEBIAN/control"
log "Version = $VERSION, Installed-Size = ${INSTALLED_KB} KiB"

# ---------------- 4. 打包 ----------------
log "生成 $DEB"
dpkg-deb --build --root-owner-group "$PKGROOT" "$DEB" >/dev/null
log "完成：$(du -h "$DEB" | cut -f1)"

# 源码包（不含 build/dist 与任何字节码）
log "生成源码包"
tar --exclude='./build' --exclude='./dist' \
    --exclude='__pycache__' --exclude='*.pyc' \
    -czf "$DIST/${PKG}-${VERSION}.tar.gz" -C "$ROOT" \
    src packaging extensions README.md docs build-deb.sh
log "完成：$DIST/${PKG}-${VERSION}.tar.gz"

# ---------------- 5. 可选核验 ----------------
# 静态核验：这些项都是曾经踩过的坑，回归一次很便宜
verify_structure() {
    log "结构核验"
    local fail=0

    # 1) conffiles 必须是 /etc 下的真实文件
    while IFS= read -r entry; do
        case "$entry" in ''|\#*) continue ;; esac
        case "$entry" in
            /etc/*) ;;
            *) printf '  [FAIL] conffiles 非 /etc 路径: %s\n' "$entry"; fail=1 ;;
        esac
        [ -f "$PKGROOT$entry" ] || { printf '  [FAIL] conffiles 缺文件: %s\n' "$entry"; fail=1; }
    done <"$PKGROOT/DEBIAN/conffiles"

    # 2) 不得往 /usr/local 装文件（Debian 政策 9.1.4，/usr/local 归管理员）
    if [ -d "$PKGROOT/usr/local" ] && [ -n "$(find "$PKGROOT/usr/local" -type f 2>/dev/null)" ]; then
        printf '  [FAIL] 包内含 /usr/local 下的文件\n'; fail=1
    fi

    # 3) 停止逻辑不能按启动器路径匹配：exec 之后 argv 是 "python3 -m kiosk"
    if grep -Rqs -E 'pkill[^|]*(-f[^|]*)?/usr/bin/kiosk-run' "$PKGROOT/usr" "$PKGROOT/DEBIAN"; then
        printf '  [FAIL] 仍有按 kiosk-run 路径的 pkill（杀不掉 exec 后的 python3）\n'; fail=1
    fi

    # 4) 不得硬写 greeter-session（UOS 默认 greeter 不是 gtk greeter）
    if grep -qs '^[[:space:]]*greeter-session' \
        "$PKGROOT/etc/lightdm/lightdm.conf.d/60-kiosk.conf.example"; then
        printf '  [FAIL] LightDM 模板硬写了 greeter-session\n'; fail=1
    fi

    # 5) display-setup-script 必须指向包内真实可执行文件
    script=$(sed -n 's/^[[:space:]]*display-setup-script=//p' \
        "$PKGROOT/etc/lightdm/lightdm.conf.d/60-kiosk.conf.example")
    if [ -z "$script" ]; then
        printf '  [FAIL] 模板缺少 display-setup-script\n'; fail=1
    elif [ ! -x "$PKGROOT$script" ]; then
        printf '  [FAIL] display-setup-script 指向包外或不可执行: %s\n' "$script"; fail=1
    fi

    # 6) 可执行位
    for f in usr/bin/kiosk-run usr/bin/kiosk-preflight usr/sbin/kioskctl \
             usr/lib/kiosk/kiosk-session.sh \
             DEBIAN/postinst DEBIAN/prerm DEBIAN/postrm; do
        [ -x "$PKGROOT/$f" ] || { printf '  [FAIL] 缺少可执行位: %s\n' "$f"; fail=1; }
    done

    # 6.1) 桌面图标：快捷方式内容与图标资源必须齐全
    desktop="$PKGROOT/usr/share/applications/kiosk-preflight.desktop"
    icon="$PKGROOT/usr/share/icons/hicolor/scalable/apps/kiosk-suite.svg"
    [ -f "$desktop" ] || { printf '  [FAIL] 缺少桌面快捷方式\n'; fail=1; }
    [ -f "$icon" ] || { printf '  [FAIL] 缺少 kiosk-suite 图标\n'; fail=1; }
    if [ -f "$desktop" ]; then
        grep -qs '^Exec=pkexec /usr/bin/kiosk-preflight' "$desktop" \
            || { printf '  [FAIL] 桌面快捷方式未通过 pkexec 提权\n'; fail=1; }
        grep -qs '^Icon=kiosk-suite' "$desktop" \
            || { printf '  [FAIL] 桌面快捷方式图标名不匹配\n'; fail=1; }
    fi

    # 7) 包内不得有字节码
    if [ -n "$(find "$PKGROOT/usr/lib/python3/dist-packages" -name '*.pyc' -print -quit 2>/dev/null)" ]; then
        printf '  [FAIL] 包内存在 .pyc\n'; fail=1
    fi

    [ "$fail" -eq 0 ] || die "结构核验未通过"
    log "结构核验通过"
}

if [ "${1:-}" = "--verify" ]; then
    verify_structure

    log "包信息"
    dpkg-deb --info "$DEB"
    log "包内文件清单"
    dpkg-deb --contents "$DEB"

    log "解包后无头自检"
    rm -rf "$BUILD/extract"
    mkdir -p "$BUILD/extract"
    dpkg-deb -x "$DEB" "$BUILD/extract"
    PYTHONPATH="$BUILD/extract/usr/lib/python3/dist-packages" \
        python3 -m kiosk --self-test \
        --ui-dir "$BUILD/extract/usr/share/kiosk-ui" \
        --extensions-dir "$BUILD/extract/usr/lib/kiosk/extensions" \
        --config "$BUILD/extract/etc/kiosk/config.ini"
fi

log "全部完成"
