# 依赖与许可证

## 直接依赖

安装：`python -m pip install -r requirements.txt`

| 包 | 最低版本 | 许可证 | 用途 |
|---|---|---|---|
| openai | 1.109.1 | Apache-2.0 | DeepSeek API 客户端（OpenAI 兼容） |
| python-dotenv | 1.2.2 | BSD-3-Clause | 读取 .env 配置 |
| numpy | 1.24 | BSD-3-Clause | 像素级渲染计算 |
| pillow | 10.0 | HPND | 画布渲染图存档（state.png，后台离线查看） |

## 字体文件（web/fonts，第三方开源字体）

`web/index.html` 随项目打包的第三方开源字体，不依赖系统字体或 CDN；本项目只做格式转换与打包，不修改字形：

| 字体 | 文件 | 许可证 | 用途 |
|---|---|---|---|
| Fusion Pixel 12px Mono zh-Hans | `web/fonts/fusion-pixel-12px-mono-zh-hans.woff2` | OFL-1.1（无 Reserved Font Name） | 主题名、过程标题 |
| IBM Plex Sans SC Regular | `web/fonts/plex/IBMPlexSansSC-Regular.woff2` | OFL-1.1（Reserved Font Name “Plex”） | 正文、备注、主题含义 |
| IBM Plex Mono Regular | `web/fonts/plex/IBMPlexMono-Regular.woff2` | OFL-1.1（Reserved Font Name “Plex”） | 信息值、数字、主题英文 |

合计约 4.33 MiB；许可证全文见 `web/fonts/` 下的 `OFL-*.txt`。分发时保留版权声明和 OFL 全文。Plex 两款由 TTF 无损转成 woff2（构建期用 `fonttools[woff]`，运行时不依赖；原 TTF 留在 `references/fonts/plex/`）。纯格式转换不算 OFL 修改，无需改名；子集化或裁剪字形才需改名。

## 传递依赖

openai 会拉入传递依赖（anyio、certifi、distro、h11、httpcore、httpx、idna、jiter、pydantic、pydantic-core、sniffio、tqdm、typing-extensions 等），许可证全为宽松（MIT / Apache-2.0 / BSD-3-Clause / PSF-2.0）或文件级弱 copyleft（MPL-2.0：certifi、tqdm）。版本以实际安装为准（`pip show <包>` 或 PyPI）。

## 许可证结论

- 全部依赖为宽松许可证或文件级弱 copyleft，不影响本项目选择 MIT 许可证（与上游 test-agent 一致）。
- DeepSeek API 为服务调用，不构成代码依赖，不产生许可证义务。
- 原始 HTML 的 p5.js 为 LGPL-2.1：本项目不依赖 p5.js。渲染为本地复刻——后端 numpy（`xor_world.render()`，供自测验证）+ 前端原生 canvas JS（`web/index.html` 按 grid 绘制主画布，不依赖后端图片）。后端另存 `state.png`（PIL）仅作运行存档，web 不消费。

## 备注

- requirements.txt 只列直接依赖，传递依赖由 pip 自动安装。
- 新增依赖先加进 requirements.txt 再使用；升级依赖后重新核对本表。
