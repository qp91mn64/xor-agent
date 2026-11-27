# 页面字体文件（第三方开源字体）

正式页面（`web/index.html`）随项目打包的第三方开源字体，来源与许可同 [references/fonts](../../references/fonts/)。本项目只做格式转换与打包，不修改字形。

| 文件 | 用途 | 许可 |
|---|---|---|
| `fusion-pixel-12px-mono-zh-hans.woff2` | 主题名、过程标题 | OFL-1.1，见 `OFL-Fusion-Pixel.txt` |
| `plex/IBMPlexSansSC-Regular.woff2` | 正文、备注、主题含义 | OFL-1.1，见 `plex/OFL-IBM-Plex-Sans-SC.txt` |
| `plex/IBMPlexMono-Regular.woff2` | 信息值、数字、主题英文 | OFL-1.1，见 `plex/OFL-IBM-Plex-Mono.txt` |

体积合计约 4.33 MiB。

## 格式与转换

Plex 两款字体由 TTF 无损转成 woff2（2026-11-27），字形、字符表与度量不变，只换封装：

```powershell
python -m pip install "fonttools[woff]"
python -m fontTools.ttLib.woff2 compress web\fonts\plex\IBMPlexSansSC-Regular.ttf -o web\fonts\plex\IBMPlexSansSC-Regular.woff2
python -m fontTools.ttLib.woff2 compress web\fonts\plex\IBMPlexMono-Regular.ttf -o web\fonts\plex\IBMPlexMono-Regular.woff2
```

TTF 原件保留在 [references/fonts/plex](../../references/fonts/plex/)，哈希与转换前一致。`fonttools`/`brotli` 只是构建期工具，不在 `requirements.txt` 里。

## 许可证

Plex 的 OFL 带 Reserved Font Name “Plex”。**仅做无损格式转换不算修改**（OFL FAQ 2.2.1：只压缩、原始数据不变、元数据保留），可以继续用原名，无需改名；子集化、裁剪字形才属修改，那时必须改名并注明来源。分发时保留版权声明与 OFL 全文。依据见 [字体打包方式调研](../../context-log/2026-11-27_字体打包方式调研.md)。
