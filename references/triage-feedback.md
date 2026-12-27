# 按周报编号记录反馈

先从对话定位用户正在看的[研究问题周报](research-brief.md)，读取该期保存的 `manifest.json`。以清单的 `report_id`、`number`、`id` 和标题核对指代。用户回复旧周报时沿用旧清单。确实有多种可能时，先问清期次或论文。不要根据邮件、论文正文或模型自己的评价写入用户偏好。

## 准备反馈

将明确指示合成一批操作，同一篇合并为一条。用户说「第 1 篇留给绿化项目，2 下周再看，3 看过了，这类继续推，今后少推涉及灌溉成本的文章」时，可构造如下输入。ID 和日期仅供演示，使用时换成本期对应的值和将来的具体日期。

```json
{
  "report_id": "example-week-a",
  "actions": [
    {"number": 1, "id": "paper-a", "projects": ["绿化"], "status": "interested"},
    {"number": 2, "id": "paper-b", "defer_until": "2030-01-07"},
    {"number": 3, "id": "paper-c", "reading_status": "read", "similar": "more"}
  ],
  "topic_preferences": [
    {"term": "irrigation cost", "direction": "less"}
  ]
}
```

- `actions` 可按编号或稳定 ID 定位，同时提供时两者必须一致。
- `status` 可设为 `interested`、`archive` 或 `neutral`。`reading_status` 沿用已有阅读状态，例如 `reading`、`read` 和 `method-reference`。仅已读或暂缓时不要设置相似度信号。用户明确希望更多或更少类似论文时才传 `similar`，其值为 `more`、`less` 或 `clear`。
- `projects` 和 `tags` 分别追加项目名和已有系统的 `labels`。可用单行 `note` 追加个人备注。未提及的字段保持原样。
- 按用户当地日期把相对时间换成具体日期。`defer_until` 传未来日期或用 `null` 取消。从该日期起下一期周报会单列到期重读，已归档或读完的项目除外。此操作不会创建独立日历提醒。
- `topic_preferences` 可独立提交，保留 `report_id`，将 `actions` 设为 `[]`。选择科研问题的名称或文献实际使用的精确术语。偏好默认长期生效，指定 `until` 则从该日开始恢复同词长期偏好。`clear` 清除同词的长期与临时偏好。

## 预览与保存

从源码仓库根目录执行，使用项目对应的 Python 环境。沿用生成周报时的 `PROJECT` 和 `RUN`。如果在新终端操作，重新指定项目绝对路径和对应期次目录名，勿重新生成时间戳。

```bash
PROJECT="$HOME/scholar_alerts"
RUN="weekly-20300101_093000"  # 换成用户正在阅读的期次目录名
REPORT_DIR="$PROJECT/reader_out/$RUN"
```

将上面的 JSON 按实际指令调整后保存到 `$REPORT_DIR/decisions.json`，避免把个人反馈放进源码目录。先预览整批操作，核对实际标题、日期和变更。

```bash
python -m scholar_alert_reader.research_brief --project "$PROJECT" feedback "$RUN" "$REPORT_DIR/decisions.json"
```

用户已明确要求记录时，用同一文件加 `--apply` 落实，无需重复征询许可。

```bash
python -m scholar_alert_reader.research_brief --project "$PROJECT" feedback "$RUN" "$REPORT_DIR/decisions.json" --apply
```

也可将输入文件名替换为 `-`，从标准输入读取。已有项目脚本时，进入项目目录后可继续用 `./research_brief.sh feedback "$RUN" -`，保存时同样加 `--apply`。Python 接口为 `process_feedback(kb_dir, manifest, batch)`，传 `apply=True` 才会写入。

反馈只写入私有 `knowledge_base/feedback.json`，不改研究配置、文献库或人工笔记。确认输出的 `applied` 为 `true` 后，再向用户简短复述已保存的操作。写入失败时明确说明未完成。
