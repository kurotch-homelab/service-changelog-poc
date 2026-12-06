# service-changelog-poc

公式の更新履歴を読み、情シス向けの日本語の日報（Slack または Discord）を作ります。通常の HTML ページは URL を登録すると、Claude Code CLI が本文から個々のリリースを抽出します。既定の設定は Claude の HTML 更新履歴と、Claude Code・GitHub CLI の公式 Atom です。[Claude の更新履歴](https://claude.com/changelog)

日報は「サービス → 変更カテゴリ → 個々の変更」の順で、各項目に利用への影響と出典を付けます。分類は廃止・互換性、料金・プラン、セキュリティ、新機能・改善、不具合修正、その他です。同じリリース内の変更も個別に分類します。登録した契約・用途から具体的な作業が生じる場合は、理由と次の対応を別の通知で示します。

## Docker でプレビューする

公開先は `ghcr.io/kurotch-homelab/service-changelog-poc:0.2.0`（Linux/amd64）です。最初に架空データで出力を確認できます。

```sh
image=ghcr.io/kurotch-homelab/service-changelog-poc:0.2.0
docker pull "$image"
docker run --rm --network none "$image" --fixture --dry-run
```

ソースから手元のアーキテクチャ用にビルドする場合は `docker build -t changelog:local .` を実行し、以下の `image` を `changelog:local` に変更します。CLI の再配布許諾を前提にせず、実データの実行時に利用者のコンテナが npm から公式の `@anthropic-ai/claude-code@2.1.337` を一時領域にインストールします。`--claude-version` でこの経路を確認できます。npm への HTTPS 接続と、実行可能な書き込み先 `/tmp` が必要です。[公式インストール手順](https://code.claude.com/docs/en/setup)・[Anthropic 商用規約](https://www.anthropic.com/legal/commercial-terms)

このリポジトリの `services.json` を編集し、シェルに `CLAUDE_CODE_OAUTH_TOKEN` を設定して実データをプレビューします。プレビューはモデルを呼び出し、SQLite の既読状態を保持します。

```sh
docker volume create changelog-state
docker run --rm --read-only --tmpfs /tmp:rw,exec \
  -v changelog-state:/data -v "$PWD/services.json:/config/services.json:ro" \
  -e CLAUDE_CODE_OAUTH_TOKEN "$image" --config /config/services.json --dry-run
```

配信する場合だけ、シェルに `SLACK_WEBHOOK_URL` を設定し、同じコマンドの `"$image"` の前に `-e SLACK_WEBHOOK_URL` を加え、末尾を `--post` に変更します。以後も同じボリュームを使います。状態ファイルは `/data/monitor.sqlite` です。

Discord だけで運用する場合は、同じ Docker コマンドに `-e DISCORD_WEBHOOK_URL` を付けて `--post` を指定します。対応・判断依頼は `action_notices: true` のとき、日報の送信成功後に別メッセージで届きます。専用チャンネルを使う場合は `-e DISCORD_ACTION_WEBHOOK_URL` も渡してください。省略時は日報と同じ URL を使います。両サービスの URL が設定されている場合は Slack のみに配信します。URL は実行環境から渡し、設定ファイルや Helm values に記録しないでください。

Discord には公式リンクを添えた `content` と `allowed_mentions: {"parse":[]}` を送ります。長い日報は最大 2,000 UTF-16 コード単位で分割します。`wait=true` の応答ごとに SQLite に次の位置を保存し、通常の再実行では未確認の部分から再開します。応答が失われた場合や、受理直後の記録前に停止した場合は重複する可能性があります。429 は秒数を示す `Retry-After` または `retry_after` に従い、30 秒を超える待機は次回実行に持ち越します。[Webhook](https://docs.discord.com/developers/resources/webhook#execute-webhook)・[メンション](https://docs.discord.com/developers/resources/message#allowed-mentions-object)・[レート制限](https://docs.discord.com/developers/topics/rate-limits)


## Helm 3 で日次実行を設定する

Kubernetes 1.27 以降、ReadWriteOnce PVC を割り当てられる StorageClass と Linux/amd64 ノードが必要です。既定は UTC 09:00、スケジュール停止、fixture のプレビューです。

```sh
chart=oci://ghcr.io/kurotch-homelab/charts/service-changelog-poc
helm pull "$chart" --version 0.2.0
helm template digest "$chart" --version 0.2.0
helm upgrade --install digest "$chart" --version 0.2.0
kubectl create job --from=cronjob/digest digest-preview
kubectl logs -f job/digest-preview
```

実データを確認するには、同じ namespace に既存 Secret を用意し、次の設定で更新します。再度停止中の CronJob から一意の名前で Job を手動作成できます。`--set-file` には契約・用途などの設定のみを渡し、認証情報は Secret に置きます。

```sh
helm upgrade --install digest "$chart" --version 0.2.0 \
  --set-file servicesJson=services.json --set fixture=false,oauth.secretName=changelog-auth \
  --set timeZone=Asia/Tokyo --set-string 'schedule=0 9 * * *'
```

OAuth の既定キーは `CLAUDE_CODE_OAUTH_TOKEN` です。日次の実配信を開始するときだけ、この更新コマンドに `--set suspend=false,post=true,slack.secretName=changelog-slack` を加えます。Slack の既定キーは `SLACK_WEBHOOK_URL` です。各 Secret のキー名は `oauth.key` と `slack.key` で変更できます。重複実行は `Forbid` で抑止します。手動 Job はスケジュールと重ならないよう停止中に実行してください。

Discord 用の Secret 参照例は `examples/discord-values.yaml` にあります。既存 Secret に同名の環境変数キーを用意し、`helm template digest "$chart" --version 0.2.0 -f examples/discord-values.yaml` で確認します。`discordAction` を省略すると日報チャンネルに対応依頼を送ります。キー名は `discord.key` と `discordAction.key` で変更できます。

既存 PVC を使う場合は `--set persistence.existingClaim=CLAIM` を指定します。chart が作成した PVC はアンインストール時に削除されるため、状態を残すには事前にバックアップするか既存 PVC を使います。独自イメージはクラスタが取得できるレジストリに push して `image.repository` と `image.tag` を指定します。kind では `kind load docker-image changelog:local` と `--set image.repository=changelog,image.tag=local` も使えます。別アーキテクチャ用には `nodeSelector.kubernetes\.io/arch` も変更してください。chart を手元から使う場合は `"$chart" --version 0.2.0` を `./charts/service-changelog-poc` に置き換えます。

リリース担当者は chart の version と appVersion を同じ未使用のバージョンに更新し、検証済みのコミットに対応する `vX.Y.Z` タグを push します。GitHub-hosted runner がテスト後にイメージと OCI chart を GHCR に公開します。リリースタグは再利用せず、作成権限は信頼する担当者に限定してください。初回公開では両パッケージの visibility を Public に設定し、匿名 pull のジョブを確認します。

## HTML の更新履歴を登録する

`services.json` の `services` に次の形式で追加します。契約と用途は架空の記入例です。

```json
{
  "name": "Claude",
  "url": "https://claude.com/changelog",
  "plan": "架空の法人契約C（例）",
  "use_case": "社内ファイルのアップロード制御を検証"
}
```

公開 HTTPS ページの最終 URL を指定します。HTML の取得先はこの URL だけです。スクリプト、ナビゲーション等を除き、main があればその範囲を優先します。入力上限は取得 2 MiB、先頭から最大200行・本文計24,000文字・1行1,000文字です。モデルには行番号、本文、見出しレベル、出典アンカーを渡し、変更単位のタイトル行と根拠行を選ばせます。表示するリンクは元ページの同一オリジンのリンク、実在する断片 ID、または登録 URL を使用します。新着が先頭にあり、サーバーが本文を HTML として返すページを想定しています。

同じ可読内容の再取得では抽出を省略します。本文の前にお知らせが挿入されて行番号が動いても、項目固有のリンクや見出しアンカーで照合します。固有リンクがない項目は原文タイトルも識別に使うため、見出しの改題で別項目として検出する場合があります。日付が必要な通知では該当する変更の根拠本文から期限の引用を検証します。抽出結果が空、範囲外、別の見出しにまたがる場合や、JavaScript が必須で本文が取得できない場合はエラー終了し、そのページの取得位置を維持します。

## 放置すると設定が変わる告知を確認する

「現状を維持するには管理者から連絡」「unless you decline」のような告知では、個々の変更について対象者、何もしなかった場合の結果、選択の根拠、辞退方法、辞退期限、展開・発効日を原文から抽出します。登録したプラン・用途が該当すれば、日報に **【要判断】** を表示し、追加通知が有効な場合は管理者に判断を依頼します。申請や設定操作は管理者が行います。

| 告知・適用条件 | 日報と追加通知 |
| --- | --- |
| 対象の契約で、自動適用を辞退できる | カテゴリ内に「要判断」。別の対応依頼に選択の根拠と手順を掲載 |
| 契約・用途だけでは適用が不明 | 「適用要確認」。別通知で対象条件の確認を依頼 |
| 対象外の契約 | 日報に「対象外」と根拠を掲載 |
| 申込制・必須変更 | 導入方式を明示。ほかに具体的な作業があればその対応を通知 |

次の例は架空の Business 契約向けの英語告知です。サービス名、設定、リンク、日付、モデル応答はすべて教材用です。

```sh
python3 monitor.py --fixture --dry-run --config examples/rollout.json
```

日報の「セキュリティ」に **【要判断】共有リンクの既定の公開範囲が広がります。** が入り、対応依頼には元の公開範囲を維持する設定手順が付きます。架空例の辞退期限は **May 10, 2031**、展開日は **June 1, 2031** です。時刻やタイムゾーンは補いません。明記された相対期限はそのまま引用します。期限を確認できない場合は「明示なし・要確認」と表示します。この設定例をコピーして `plan` を `架空 Personal` に変えると対象外、それ以外の未登録値に変えると適用要確認の fixture を試せます。

同じ告知の本文が変わると再評価し、前回の判断条件・根拠と照合します。締切の延長・削除などは **【告知更新】** として通知し、同一リリース内の変わっていない項目は再送を抑えます。配信待ちの旧条件も更新し、同じ日報に含まれる別の変更は保持します。旧版 SQLite からの初回は再取得した内容を比較の起点にします。旧版で既読の項目について、その起点より前の変更は復元できません。

## まず架空の通知を確認する

Linux または macOS と Python 3.10 以降を使います。リポジトリ直下で実行します。

```sh
python3 monitor.py --fixture
python3 -m unittest -v
```

fixture は通信・認証・状態保存を使わず、本体と同じ抽出検証・整形・配信待ち処理を通ります。Claude の HTML には実ページの見出し・根拠の短い抜粋を収録しています。抽出する行と日本語評価は固定です。Atom の変更内容と期限、全サービスの契約・用途は架空です。以下は日報と個別通知の抜粋です。

```text
■ Claude
【セキュリティ】
• ベータ版で、対象ファイルのアップロードを保存前に拒否できます。
利用への影響　社内ファイルの持ち出し対策を検証する環境に関係します。
<https://claude.com/changelog/inference-hooks-check-uploaded-files|公式リリース>

■ GitHub CLI
【廃止・互換性】
• リリース一覧の旧フィールドが廃止されます。
利用への影響　旧フィールドを参照する夜間CIは一覧を取得できなくなります。
<https://github.com/cli/cli/releases/tag/v2.106.1|公式リリース>
【不具合修正】
• リリース一覧の重複行が修正されました。
利用への影響　夜間CIの一覧集計で二重計上を避けられます。
<https://github.com/cli/cli/releases/tag/v2.106.1|公式リリース>

対応依頼｜GitHub CLI
リリース一覧の旧フィールドが廃止されます。
対象　架空の契約B（例）／夜間CIでのリリース一覧取得
理由　旧フィールドを参照する夜間CIは一覧を取得できなくなります。
次の対応　夜間CIの参照項目を確認し、該当するジョブを新形式で試験してください。
期限（原文）　Migrate CI consumers by 2030-06-30.
<https://github.com/cli/cli/releases/tag/v2.106.1|公式リリース>
```

## 実データでプレビューする

1. 公式 Claude Code CLI を導入し、`claude --version` と `claude --help` を確認します。検証版は 2.1.337 です。[公式セットアップ](https://code.claude.com/docs/en/setup)
2. 録画・ログ収集のない個人端末で `claude setup-token` を実行します。発行された値はシークレットストアから実行環境の `CLAUDE_CODE_OAUTH_TOKEN` に注入します。値をコマンドライン、設定ファイル、チャットに書く必要はありません。[OAuth 認証](https://code.claude.com/docs/en/authentication)
3. `services.json` を `services.local.json` にコピーし、サービスごとの `plan` と `use_case` を編集します。この2項目とリリース情報はモデルに送信されます。HTML には `url`、GitHub Releases Atom には `feed` を1つ指定します。`first_run_limit` は初回の各サービスの対象リリース数（1〜10）、`action_notices` は追加通知の有無です。
4. `python3 monitor.py --config services.local.json --dry-run` を実行します。既存状態のスナップショット上で未処理分と配信待ちをプレビューします。実フィードとモデルを利用するため、再実行するとモデル利用量が発生し得ます。引数を省略した場合もプレビューです。

HTML の項目抽出と各新着の評価には共通の CLI ランナーを使います。空の一時 HOME・作業ディレクトリで `--print --tools "" --disallowedTools 'mcp__*' --strict-mcp-config --disable-slash-commands --setting-sources "" --no-session-persistence` を指定します。取得本文は信頼できないデータとして標準入力の JSON に格納します。子プロセスに渡す環境を限定しています。各変更の根拠が原文に存在することを検証し、生成文は Slack ではプレーンテキストで表示し、Discord ではメンションを無効にします。[CLI リファレンス](https://code.claude.com/docs/en/cli-reference)

## 日次実行と再試行

配信する場合のみ実行環境に Slack または Discord の Webhook URL を注入します。以下は毎日 09:00（スケジューラーの現地時刻）に実行するための cron 記述例です。導入先の絶対パスと CLI の PATH を合わせ、同じ状態ファイルを継続利用してください。

```cron
0 9 * * * cd /opt/service-changelog-poc && /usr/bin/python3 monitor.py --config services.local.json --state /var/lib/service-changelog/monitor.sqlite --post
```

- 初回は抽出した先頭から設定件数だけを評価し、残りを既読として記録します。以降は ETag・Last-Modified による条件付き GET と保存した項目 ID を併用します。Atom の ID は従来のリリース URL を利用します。停止中に掲載範囲から消えた更新や、モデルが識別できなかった項目は日報から漏れる場合があります。
- 新着と取得位置を SQLite にまとめて保存します。要約に失敗した項目は次回再処理し、他のサービスは続行します。ダイジェストと追加通知は配信前に保存し、Slack の `ok` または Discord のメッセージ ID を確認して取り除きます。追加通知は対応するダイジェストの成功後に送ります。
- 429 と一時的な 5xx は最大3回、短い待機を挟んで送信します。長い Retry-After は次回に持ち越します。失敗時は終了コード 1。取得結果が 304 でも要約・配信待ちを再試行します。送達後の通信断や確認保存前の停止では、Incoming Webhook の性質上、再送が重複する場合があります。並行する配信プロセスは状態ファイルのロックで排他します。
