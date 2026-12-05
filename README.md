# service-changelog-poc

情シス向けの日次リリース確認ツール。Claude Code と GitHub CLI の公式 GitHub Releases から新着を取得し、登録した契約・用途への影響を Claude Code CLI で日本語に要約します。サービスごとに短いダイジェストを作成し、作業が必要な場合は別メッセージに対象・理由・次の対応を載せます。

## まず架空の通知を確認する

Linux または macOS と Python 3.10 以降を使います。リポジトリ直下で実行します。

```sh
python3 monitor.py --fixture
python3 -m unittest -v
```

fixture は通信・認証・状態保存を使わず、同梱の Atom と固定の評価結果を本体の整形・配信待ち処理に通します。契約名、用途、変更内容、期限はすべて架空です。リンクは表示例として実在するリリースを指しています。

```text
サービス更新｜GitHub CLI（1件）
架空例 v2.106.1　リリース一覧の旧フィールドが廃止されます。
利用への影響　旧フィールドを参照する夜間CIは一覧を取得できなくなります。
<https://github.com/cli/cli/releases/tag/v2.106.1|公式リリース>

対応依頼｜GitHub CLI
架空例 v2.106.1
対象　架空の契約B（例）／夜間CIでのリリース一覧取得
理由　旧フィールドを参照する夜間CIは一覧を取得できなくなります。
次の対応　夜間CIの参照項目を確認し、該当するジョブを新形式で試験してください。
期限（原文）　Migrate CI consumers by 2030-06-30.
<https://github.com/cli/cli/releases/tag/v2.106.1|公式リリース>
```

## 実データでプレビューする

1. 公式 Claude Code CLI を導入し、`claude --version` と `claude --help` を確認します。検証版は 2.1.337 です。[公式セットアップ](https://code.claude.com/docs/en/setup)
2. 録画・ログ収集のない個人端末で `claude setup-token` を実行します。発行された値はシークレットストアから実行環境の `CLAUDE_CODE_OAUTH_TOKEN` に注入します。値をコマンドライン、設定ファイル、チャットに書く必要はありません。[OAuth 認証](https://code.claude.com/docs/en/authentication)
3. `services.json` を `services.local.json` にコピーし、サービスごとの `plan` と `use_case` を編集します。この2項目とリリース情報はモデルに送信されます。`feed` には公式リポジトリの `https://github.com/OWNER/REPO/releases.atom` を指定します。`first_run_limit` は初回の各サービスの通知件数（1〜10）、`action_notices` は追加通知の有無です。
4. `python3 monitor.py --config services.local.json --dry-run` を実行します。既存状態のスナップショット上で未処理分と配信待ちをプレビューします。実フィードとモデルを利用するため、再実行するとモデル利用量が発生し得ます。引数を省略した場合もプレビューです。

CLI は空の一時 HOME・作業ディレクトリで起動します。`--print --tools "" --disallowedTools 'mcp__*' --strict-mcp-config --disable-slash-commands --setting-sources "" --no-session-persistence` を指定し、システム指示は固定、フィードは標準入力の JSON に格納します。子プロセスに渡す環境を限定しています。モデル出力はフィールドを検証し Slack のプレーンテキストで表示します。リンクは Atom 内の同一リポジトリのリリース URL を使用します。期限欄には原文と一致し期限表現を含む引用のみを採用します。内容や適用条件の最終確認には公式リリースを参照してください。[CLI リファレンス](https://code.claude.com/docs/en/cli-reference)

## 日次実行と再試行

配信する場合のみ Slack Incoming Webhook を用意し、実行環境に `SLACK_WEBHOOK_URL` を注入します。以下は毎日 09:00（スケジューラーの現地時刻）に実行するための cron 記述例です。導入先の絶対パスと CLI の PATH を合わせ、同じ状態ファイルを継続利用してください。

```cron
0 9 * * * cd /opt/service-changelog-poc && /usr/bin/python3 monitor.py --config services.local.json --state /var/lib/service-changelog/monitor.sqlite --post
```

- 初回はフィード先頭から設定件数だけを要約し、残りを既読として記録します。以降は ETag・Last-Modified による条件付き GET とリリース URL の一意制約を併用します。同じタグの本文編集や並び替えは再通知しません。取得停止中に Atom の掲載範囲から消えたリリースは復元できません。
- 新着と取得位置を SQLite にまとめて保存します。要約に失敗した項目は次回再処理し、他のサービスは続行します。ダイジェストと追加通知は配信前に保存し、Slack の `ok` を受け取ったメッセージごとに取り除きます。追加通知は対応するダイジェストの成功後に送ります。
- 429 と一時的な 5xx は最大3回、短い待機を挟んで送信します。長い Retry-After は次回に持ち越します。失敗時は終了コード 1。取得結果が 304 でも要約・配信待ちを再試行します。送達後の通信断や確認保存前の停止では、Incoming Webhook の性質上、再送が重複する場合があります。並行する配信プロセスは状態ファイルのロックで排他します。
