# 第三方组件声明（Third-Party Notices）

本项目本体（LightDM-Based Kiosk Runtime Framework，包名 `kiosk-suite`；
含 `src/`、`extensions/`、前端资源、打包脚本等）采用
[Apache License 2.0](LICENSE)。

`packaging/usr/lib/kiosk/zinnia/` 下的两个文件**不是**本项目的作品，也不属于
Apache-2.0 范围，随安装包一并分发以支持离线手写识别。它们各自保留原始许可，
与项目代码仅通过文件路径调用，属于聚合分发（mere aggregation），不构成衍生作品。

---

## 1. libzinnia.so.0

| 项 | 内容 |
| --- | --- |
| 文件 | `packaging/usr/lib/kiosk/zinnia/libzinnia.so.0` |
| 来源 | Debian 包 `libzinnia0`（版本 0.06-6，buster 构建，glibc ≥ 2.14） |
| 上游 | <http://zinnia.sourceforge.net/>，作者 Taku Kudo |
| 许可证 | BSD 3-Clause |
| 版权 | Copyright © 2008 Taku Kudo `<taku@chasen.org>` |

可替换性：该文件为标准 ELF 共享库，运行时不与项目代码链接，直接替换同目录下的
同名文件即可使用系统包（`apt install zinnia`）提供的版本。

```
Redistribution and use in source and binary forms, with or without modification, are
permitted provided that the following conditions are met:

 * Redistributions of source code must retain the above
   copyright notice, this list of conditions and the
   following disclaimer.

 * Redistributions in binary form must reproduce the above
   copyright notice, this list of conditions and the
   following disclaimer in the documentation and/or other
   materials provided with the distribution.

 * Neither the name of Taku Kudo nor the names of its contributors
   may be used to endorse or promote products derived from this software
   without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND ANY EXPRESS OR IMPLIED
WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A
PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT OWNER OR CONTRIBUTORS BE LIABLE FOR
ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS
INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR
TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF
ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

---

## 2. handwriting-zh_CN.model

| 项 | 内容 |
| --- | --- |
| 文件 | `packaging/usr/lib/kiosk/zinnia/handwriting-zh_CN.model` |
| 来源 | Debian 包 `tegaki-zinnia-simplified-chinese`（版本 0.3-3） |
| 上游 | <https://github.com/mathieu/tegaki> / tegaki 项目 |
| 许可证 | **LGPL-2.1 or later** |
| 版权 | Copyright © 2009 Mathieu Blondel |

许可证全文见 [licenses/LGPL-2.1.txt](licenses/LGPL-2.1.txt)。

LGPL-2.1 §6 的合规说明：

* **可以替换**：模型是独立数据文件，位于 `/usr/lib/kiosk/zinnia/`，不嵌入任何
  可执行文件；用户可用同格式模型替换（例如 `apt install tegaki-zinnia-simplified-chinese`
  或用自己的模型覆盖同名文件），无需重新链接本项目。
* **源码可得**：模型由 tegaki 项目公开提供，Debian 源包为
  `tegaki-zinnia-simplified-chinese`（`apt-get source tegaki-zinnia-simplified-chinese`）。
* **声明保留**：本文件与 `licenses/LGPL-2.1.txt` 随发行版一并提供。

---

## 3. 只在运行时通过 apt 依赖、不随包分发的组件

以下组件不在本仓库/安装包内，仅由 `debian/control` 的 `Depends` / `Recommends`
声明，各自遵循其发行版许可：

| 组件 | 用途 | 许可（以发行版为准） |
| --- | --- | --- |
| `python3-gi`、`gir1.2-gtk-3.0`、`gir1.2-webkit2-*` | GTK/WebKit 前端 | LGPL-2.1+ / BSD |
| `python3-pyudev` | 外设热插拔（可选） | LGPL-2.1+ |
| `fonts-noto-cjk` | 中文显示与手写字模渲染 | SIL OFL 1.1 |
| `lightdm` | 显示管理器 | GPL-2+/LGPL-2+ |

本项目不修改、不重新分发这些组件。

---

## 4. 前端资源

`src/kiosk/frontend/` 下的 HTML/CSS/JS 全部为本项目自研，**没有引入任何第三方
JS 库、CDN 资源或字体文件**（页面只引用系统字体）。
