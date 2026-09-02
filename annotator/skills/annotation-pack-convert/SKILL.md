---
name: annotation-pack-convert
description: 把「带资产的人工交付包」（游戏 HTML + GLB 资产 + 评分点散在 markdown 里）转换成人工标注器能直接导入试玩的标准格式。当用户说"这个题目包能不能标注 / 转换一下这个交付包 / 导入标注器 / 丢进标注器跑不起来 / 带 glb 的包怎么弄"时使用。已知四种结构有现成转换器可直接跑；遇到没见过的新结构，本 skill 指导你读懂它、判断入口与资产布局、再决定怎么转。
---

# 带资产题目包 → 可标注格式

标注器只认**标准格式**（下称格式A，跑题器产物）。人工交付的带资产包每次结构都不一样，
必须先转换。转换器 `annotator/scripts/convert_asset_pack.py` 覆盖了四种已知结构；
**遇到新结构时，先读懂再动手，不要硬套 `--format`。**

转换成功的判据只有一个：**转出来的每个模型每一轮，在标注器里能真的玩起来**（HTML 200、
three.js 200、GLB 200、浏览器里 canvas 有画面）。文件转过去了但游戏白屏，等于没转。

## 一、先跑一次自动转换

```bash
cd annotator
.venv/bin/python scripts/convert_asset_pack.py <源zip或已解压目录> <输出目录> [--format auto|cafe|l4d|corner|selfcontained]
```

- `source`：`.zip` 或已解压目录都行。
- `output`：**必须不存在**，会新建。
- `--format`：默认 `auto` 自动探测。**先用 auto**；只有 auto 判错时才手动指定。
- 输出到 stdout 一行 JSON：`{"output": ..., "format": ..., "report": {...}}`。
- 产物里有 `conversion-report.json`，记录来源格式、每轮评分点来源与置信度、入口回退、
  轮次一致性、资产去重与体积等。**转换后必读这份报告**。

转出来的目录直接放进 `annotator/data/annotation_packs/<任意包名>/`，
在标注器界面点「重新扫描 data/annotation_packs」即可出现。

## 二、四种已知结构（auto 能认）

| 代号 | 长相 | 资产/引擎 | 坑 |
|---|---|---|---|
| `cafe` | 根 `rouds/cpN/`（**拼写少个 n**）+ 具名模型目录 `<model>/rouds/cpN/` | three 走 **CDN**；glb 在根 `assets/`，有的模型用绝对 `/assets/`、有的自带副本 | 依赖联网；曾出现入口文件叫 `index copy.html` |
| `l4d` | `models/<model>/cpN/index.html` | 引 `../../three.min.js` 与 `../../assets/`，但 **glb 实际在 `rounds/assets/`**，`models/assets/` 不存在 | 不修资产路径就整包白屏；glb 很大（单个 60MB+），**必须去重**否则体积爆炸 |
| `corner` | `validation-runs/<model>/rounds/cpN/index.html` | 每模型自带 `assets/`（three + glb），**本身自洽** | 体积大；另有 `ground-truth/` 参考实现不是模型产物，别当成一个模型 |
| `selfcontained` | 根 `rounds/cpN/` + 具名模型 `<model>/rounds/cpN/` | three 与全部 glb **base64 内联在 HTML 里**（单文件 1–2MB），包里 0 个 glb 文件 | **最好处理**：原样搬运，**不要**改 importmap / 不要试图"本地化 three"，改了反而弄坏 |

评分点来源也各不相同：`cN_evaluation_bilingual.md`、`scores/score_<model>.md`、
`evaluation/ROUND_RUBRICS_V4.md`、`<model>/SCORECARD.md`、`供题文档.md`、
`supporting_materials/*.txt`。转换器会尽力解析，解析质量记在报告里。

## 三、遇到没见过的新结构

auto 探测失败、或转出来玩不了时，按这个顺序摸清楚它，**不要猜**：

1. **列结构**：解包后看两三层目录，找出「哪个目录是一个模型」「哪一层是轮次」。
   模型通常是并列的具名目录（模型名/厂商名），轮次通常是 `cp1..cpN` / `round-N` / `c1..cN`。
   注意**根目录本身可能就是一个模型**（cafe / selfcontained 都这样：根 `rounds/` 是一个模型，
   另有一个具名模型目录），这时根那个模型的名字要从 README / 评分文件 / 材料里推断。
2. **找可玩入口**：每轮的 `index.html`（可能叫别的名字，或有 `index copy.html` 这种）。
   用「这个 HTML 里有没有 three.js / canvas / 游戏逻辑」判断，别只看文件名。
3. **看它怎么引资产**——这是最容易翻车的一步。打开入口 HTML，找出：
   - three.js 从哪来：本地相对路径 / CDN importmap / base64 内联；
   - glb 怎么加载：相对路径（`assets/x.glb`）、上跳路径（`../../assets/x.glb`）、
     根绝对路径（`/assets/x.glb`）、还是 base64 内联；
   - **然后到磁盘上核对这些路径到底存不存在**。l4d 那个坑就是 HTML 写 `../../assets/`
     但那里根本没有资产。路径写了什么与资产在哪，是两件事，都要各自读一遍。
4. **判断要不要改写路径**：能不改就不改（自包含的一律原样搬）。必须改时，
   优先**把资产摆到 HTML 期望的位置**，而不是改 HTML——改 HTML 容易漏改、也容易破坏内联逻辑。
5. **找评分点**：翻 markdown 表格（逐轮评分表、量表、SCORECARD）。解析不出完美没关系，
   但每轮至少要有真实的多条评分点；**确实缺来源的轮次要显式标注"来源缺失"**，
   不能用一条占位混过去（标注同学会以为这轮就这么点内容）。
6. 若结构与四种之一足够接近，改用 `--format <最接近的>` 再试；差得远就说明需要扩展转换器，
   把你摸清的结构特征报告给用户，由他决定是否扩展代码。

## 四、转换后必须验收（否则不算完成）

```bash
# 1. 体积合理：产物不应远大于源包
du -sh <输出目录>
# 2. 结构：各模型轮次集合一致
# 3. 起标注器，扫描后抽查
```
逐项确认，**每项都要实际取到，不要只看文件存在**：

- [ ] `conversion-report.json` 里 `round_sets_consistent` 为 true（各模型轮次一致，
      否则跨模型对比会缺轮）；不一致要能解释原因。
- [ ] 每轮评分点数 > 1（全是 1 通常意味着解析失败退化成占位）。
- [ ] 抽 2–3 个「模型 × 轮次」组合，HTTP 取入口 HTML → **200**。
- [ ] 取 three.js / 一个 glb → **200**（自包含格式跳过，它没有外部资产）。
- [ ] **用浏览器真打开一轮**，确认 canvas 有画面、控制台没有致命报错。
- [ ] 体积没有异常膨胀：对照报告里的资产去重指标（唯一实体数 vs 引用数）。
      历史事故：l4d 源包 460MB 的 17 个 glb 被复制成 1020 份、27GB。

## 五、注意

- **磁盘**：这类包很大（几百 MB 到 1GB），转换会产生新副本。转前看一眼可用空间，
  验证完及时清理临时输出，不要在盘里堆多份同一个包。
- **视频不转**：源包里的 `final.mp4` / 参考录像不是标注对象，转换器会跳过。
- **不要改源包**：转换只读源、只写输出目录。
- **报告要如实**：解析置信度低、某轮来源缺失、cafe 需要联网这类限制，都要明确告诉用户，
  不要因为"能跑起来"就略过。
