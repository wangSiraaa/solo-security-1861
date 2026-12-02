# 本地协作字幕编辑器

一套无第三方依赖的本地双目录协作编辑器。馆内目录同时保存公开台词与私有旁注；合作社目录和交换包只包含经过白名单导出的公开数据。

## 选定的撤销权方案

采用题目中的第二种方案：

> **交付时给合作社分出一条自主的公开编辑史。**

具体权限是：

- 合作社端可以在断线时编辑、`undo`、`redo` **本人的公开操作**，这些操作有独立的 `PUB-C-####` 编号。
- 已交付公开分支的撤回权归合作社分支：它可用 `withdraw-delivered` 追加一笔新的合作社公开撤回；历史不会被馆内远程抹掉。
- 馆内对**尚未交付**的混合笔可以整笔撤销，公开字句和私有旁注在一次本地裁定中一起回退。
- 混合笔的公开半笔一旦交付并确认，馆内不能再把整笔事务从共同历史中抹除。馆内撤混合笔时：
  - 私有半笔在馆内撤销；
  - 同时生成一笔**新的、独立编号的公开订正提案**；
  - 该提案回到合作社端，按最后确认的共同公开底稿做三方合并。
- 合并始终只看公开锚点和公开字符区间，不读取、不导出私有旁注或其全文偏移。

这保留了合作社离线撤销/重做的确定性；代价是馆内已交付混合笔不再有跨边界的原子整笔撤销，只能做公开订正。

## 一键验证

```bash
bash ./demo.sh
```

它会运行：

1. 28 个单元测试（含 17 个借阅台出处/额度测试）；
2. 37 项内置端到端断言，生成在 `demo-run/`；
3. 独立进程的 CLI 场景，生成在 `cli-run/`。

只运行内置场景：

```bash
python3 -m collab_editor demo --root ./demo-run
cat ./demo-run/DEMO-REPORT.md
```

只运行两条同文句的真实 CLI 流程：

```bash
bash examples/scenario.sh ./cli-run
```

## 目录与信任边界

```text
museum/
  collab.json
  doc.json                 # 公开锚点和公开文本
  history.json             # 公开史
  public.txt               # 可发出的公开稿
  outbox/                  # 白名单公开包
  reports/                 # 公开合并答复
  conflicts/               # 公开冲突单
  private/                 # 0700
    private.json           # 旁注、全文位置、内部 MX/PV 序号和混合事务映射

coop/
  collab.json
  doc.json
  history.json             # 交付后自主的公开史
  stacks.json              # 本人 undo/redo 栈，只含公开 span
  undo-policy.json
  outbox/ reports/ conflicts/

exchange/
  *.json                   # 双方实际交换的公开包/答复
```

真正不能给对方读的是 `museum/private/`。合作社目录、`exchange/`、馆内 `outbox/`、公开报告和冲突单都可接受隐私扫描：

```bash
python3 -m collab_editor audit \
  --external ./cli-run/coop \
  --external ./cli-run/exchange \
  --external ./cli-run/museum/outbox \
  --canary '你的私有旁注特征串'
```

## 两条同文句的操作方式

初始化时给两句相同文字分配不同的稳定公开锚点，例如 `A1`、`A2`。因此“改第二句”不会因为字符串相同而误中第一句；私有旁注挂在 `A1` 上，也不会用会漂移的绝对全文偏移去改写公开稿。

```bash
./collab init --root /tmp/page/museum --role museum --author museum \
  --anchor 'A1=潮水退回桥下。' \
  --anchor 'A2=潮水退回桥下。'

./collab deliver --from /tmp/page/museum --to /tmp/page/coop \
  --packet /tmp/exchange/delivery.json

./collab edit --root /tmp/page/coop --anchor A2 \
  --old '潮水退回桥下。' --text '潮水漫过桥下。'
./collab undo --root /tmp/page/coop
./collab redo --root /tmp/page/coop
./collab push --root /tmp/page/coop --out /tmp/exchange/coop.json

./collab note --root /tmp/page/museum --anchor A1 \
  --text '私有双关考证，不能出门'
./collab merge --root /tmp/page/museum \
  --packet /tmp/exchange/coop.json \
  --answer-out /tmp/exchange/answer.json
```

合并答复中的 `affected_locations` 只包含公开锚点和锚点内字符位置，例如：

```json
{
  "anchor": "A2",
  "base_start": 2,
  "base_end": 4,
  "before": "退回",
  "after": "漫过"
}
```

随后馆内可在旁注所属的同一公开锚点 `A1` 改一个字：

```bash
./collab edit --root /tmp/page/museum --anchor A1 \
  --old '潮水退回桥下。' --text '潮光退回桥下。'
./collab push --root /tmp/page/museum --peer coop \
  --out /tmp/exchange/museum.json
./collab merge --root /tmp/page/coop --packet /tmp/exchange/museum.json
```

该答复只会指出 `A1` 的一处公开 hunk；私有注不会变成第二个位置，也不会制造公共冲突。

## 同一行被双方各自切开

初始公开锚点 `L1 = 一二三四五六七八`，双方离线分别在第 2、5 个字符处插入换行：

```text
共同底稿：一二三四五六七八
馆内切点：一二 / 三四五六七八
合作切点：一二三四五 / 六七八
合并结果：一二
          三四五
          六七八
```

合并器以最后确认的共同公开底稿为 base 做三方 span 合并。不同偏移的切点会同时保留；完全相同的切点和相同插入会幂等合并；同一点插入不同文本或重叠替换会生成一张公开冲突单，指出唯一的锚点和字符区间。

冲突单位于 `conflicts/CF-####.json` 和 `.txt`，可选择：

```bash
./collab resolve --root <workspace> --conflict CF-0001 --choice ours
./collab resolve --root <workspace> --conflict CF-0001 --choice theirs
```

## 混合修改

```python
from collab_editor import Workspace

museum = Workspace("./museum")
result = museum.mixed_edit(
    "A1",
    "新的公开句子",
    "新的私有旁注或对原旁注的修订",
    old="旧的公开句子",
    note_id="NT-0001",       # 可选：修订既有旁注
)

# 未交付：整笔撤销。
museum.undo_mixed(result["internal_id"])
```

若公开半笔已经交付并确认，再次调用 `undo_mixed` 会返回：

```json
{
  "policy": "public-correction-proposed",
  "public_correction": {
    "kind": "correction",
    "corrects": "PUB-M-0001"
  }
}
```

外部包经过 `privacy.public_op_view()` 白名单构造，不会复制内部对象，因此不会带出：

- `MX-####` / `PV-####` 内部编号；
- 旁注正文或 `annotations` 字段；
- `full_text_start` / `full_text_end`；
- `internal_seq`、纯私有操作次数或私有计数；
- 馆内混合事务到公开操作的映射。

公开编号只数公开变化；纯私有注不占用、不断开公开编号。

## 教学字幕借阅台：出处与月度额度

`collab_editor/provenance.py` 在公开编辑史之外增加一层**可阅版出处**与**访客月度新来源额度**。它解决的是题目里“同一场两段字幕被同一访客领走，授权还剩几处”的核对问题。

### 出处模型

公开正文的每个可阅**位置**都追溯到档主清册里的一个**原始出处** `(来源册, place_start)`。出处以“段落”（segment）形式随版本携带：一段文本知道自己取自哪本册、从该册第几处起算。关键区别是**位置不等于句子**：

- **删改/改写**：字符仍留在原出处位置，同册内改写**不新增位置**。
- **整段移位**：每句仍记在原出处，挪动段落**不新增位置**。
- **同一行拼用两份原稿**：两个出处都保留，即使字句完全相同也仍是**两个位置**。
- **词句一样却落到另一本册**：字数完全相同的文本取自另一本册，它的出处位置变了，算**一个**新位置。
- **无出处的新写文字**：以 `edited(run_id=...)` 记作 `("_edited_", run_id)`，单独计数。

`provenance_delta(before, after)` 与 `provenance_subtract(merged, a, b)` 给出一次合并/更正到底新增、删除了哪些位置；共享祖先位置会相互抵消。更正对**旧领取不追溯**：已签收的段落仍按签收时的出处版本重放，只有之后的新选段使用更正后的出处。

### 两套可互换实现

题目要求在两种存储方式中**采用其一**，这里两套都实现，并由测试交叉验证结果一致：

- `ProvenanceLedger`：不可改的领取卷。每笔领取签署“版本快照 + 选段区间”，已读范围按旧出处重放拼成。更正后能说清新增哪几个位置，但该访客当月来回翻阅很多次时重放偏长。
- `OccupancyDesk`：电子柜。按人按原始位置留占位与“几次领过”。结算只查尚未占用的位置，检额快；同一段并发领取共享一把锁不会重复计份，重试既不新增回单，也不虚增已有位置的复领次数。

### 结算规则

- 选段是编辑后正文里的相邻区间，可带 `whole_words=True` 对齐到词边界；解析回原始出处后按**并集**计费。
- 互相重叠的选段合并核额，同一位置只算一次。
- 未超额度则接受、真实出件并返回收件回单（收件回单可由旧卷重放复原同一已读范围）。
- 超过额度则整份申请退回，报告 `new_positions`、`total_if_merged`、`already_read`。
- `reduce_limit` 把当月上限降到更小值：先到的领取优先保留，后来的领取（如只首次领到的灯册）退出；之后再用旧选段重领，仍会因含已退出位置被退回（“沿用先到节选、上限改二、申请须退回”）。
- 仅入库的预约不计入一次阅览；只有真实出件才计。

### 题目场景（`tests/test_provenance.py`）

访客额度 3，已读木札、雾签两处：

1. 已交付选本引用雾签（已读）与灯册（首次），只新增 1 处 → 合计 3，准入。
2. 若新稿两处原始出处是灯册、月照，合计 4 → 退回。
3. 上限改为 2 后，沿用先到节选重领 → 退回。
4. 两馆各签片段：一处原册内改写（出处相同，0 新增），另一处词句相同却落到另一本册（新增 1 处）——合并差额只点名后者。

```python
from collab_editor.provenance import ProvenanceLedger, placed, Edition

edition = [{"id": "A1", "segments": [
    placed("雾签句", sheet="雾签", place_start=0),
    placed("灯册句", sheet="灯册", place_start=0),
]}]
ledger = ProvenanceLedger()
ledger.register_edition("cur", edition)
ed = Edition(edition)
settlement = ledger.borrow("访客", "cur", [{"start": 0, "end": len(ed.render())}],
                          limit=3)
```

## 主要模块

- `collab_editor/document.py`：稳定锚点公开文档和 span 编辑。
- `collab_editor/merge.py`：只依赖公开 base/local/remote 的三方合并。
- `collab_editor/workspace.py`：目录存储、undo/redo、交付、包、确认、冲突和混合事务策略。
- `collab_editor/privacy.py`：白名单导出与泄漏扫描。
- `collab_editor/provenance.py`：可阅版出处、位置计数、月度新来源额度与两套借贷实现。
- `collab_editor/demo.py`：题目场景的可执行断言。
- `tests/test_collab_editor.py`：回归测试。
- `tests/test_provenance.py`：借阅台场景与两套实现的交叉验证。

## 非目标

这是本地文件协作原型，不提供实时 CRDT 协同、服务端鉴权或恶意同机用户隔离。若要把目录边界变成操作系统级保密边界，应以另一个低权限用户运行合作社端，只通过权限受限的 `exchange/` 交换包，并且不要共享整个馆内目录。
