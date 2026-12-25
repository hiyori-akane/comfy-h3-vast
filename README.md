# ComfyUI MiniMax H3 を Vast.ai で回すスクリプト

Vast.ai で GPU を借り、MiniMax H3 の動画を作って、回収して、インスタンスを破棄するまでを Mac から 1 コマンドで行う一括スクリプトです。

- 対応するZennの記事: [MiniMax H3の動画は1本いくら？Vast.aiで「使うたびに作って壊す」運用を実測](https://zenn.dev/hiyori_akane/articles/vastai-minimax-h3-manual-run)
- 元の配布: note で配布していたファイル（GitHub に移しました）
- ライセンス: このリポジトリのスクリプトは MIT License（`LICENSE`）です。MiniMax H3 のモデルは別のライセンスで、このリポジトリには含みません。

> 含めていないもの: `official/`（ComfyUI 公式のワークフロー JSON とサンプル画像）。`run.sh` が、GPUを借りる前に、固定したコミットから取得します（`sources.lock.json`）。手動で取得するときは `python3 h3.py official` を実行します。

---

# comfy-h3 — Vast.aiでMiniMax H3を1コマンド実行するスクリプト一式

Macから1コマンドで、Vast.aiのGPUインスタンスを「検索 → 作成 → セットアップ → 生成 → 回収 → 破棄」まで自動で行います。
推論にはComfyUI公式のMiniMax H3ワークフロー（T2V / I2V）を使います。

- 転送料金込みの見込み額で、いちばん安いホストを自動で選びます
- 成功・エラー・Ctrl+C・タイムアウトのどの終わり方でも、インスタンスを破棄します
- 自分の画像とプロンプトでのI2Vにも対応しています
- 実行ごとの所要秒数と費用を `cost.json` に記録します

> ⚠️ 実行するとVast.aiの料金が発生します（実測で1回あたり約0.16〜0.25ドル）。内容を理解したうえで、自己責任でご利用ください。

## 同梱物

| ファイル | 役割 |
|---|---|
| `run.sh` | Macから実行する一括スクリプト（本体） |
| `setup.sh` | インスタンス内の環境構築（ComfyUI・PyTorch・依存パッケージ） |
| `start.sh` | インスタンス内でComfyUIを起動 |
| `h3.py` | 公式テンプレートのAPI形式への変換、モデル取得、生成の投入・待機・保存 |
| `official/` | 版を固定した公式ワークフロー（T2V / I2V）とI2V用サンプル画像（同梱なし。初回の実行時に取得） |
| `sources.lock.json` | ComfyUI・テンプレート・モデルの版とSHA-256 |
| `test_h3.py` | `h3.py` の単体テスト（GPU不要・任意。先に `python3 h3.py official` が必要） |

ComfyUIは v0.37.0（コミット `73c9bad`）に固定しています。テンプレートとモデルも、コミットとSHA-256で固定しています。

## 必要なもの（Mac）

- Vast.aiのアカウント、APIキー、クレジット（最低5ドル）
- Vast CLI（`vastai`）
- `jq`、`rsync`、`ssh`、`python3`
- 専用のSSH鍵（既定は `~/.ssh/vast_h3`）

## 準備

リポジトリを置きたいフォルダ（`comfy-h3-vast/` の1つ上）で実行します。

```bash
# このリポジトリ
git clone https://github.com/hiyori-akane/comfy-h3-vast.git

# Vast CLI（uvを使う場合）
uv venv && source .venv/bin/activate
uv pip install vastai
vastai set api-key <あなたのAPIキー>

# jq と rsync
brew install jq rsync

# 専用のSSH鍵
ssh-keygen -t ed25519 -f ~/.ssh/vast_h3 -C vast-h3
```

`vastai` にPATHが通っていない場合は、環境変数 `VASTAI` でパスを指定します（下の例の `VASTAI=../.venv/bin/vastai`）。

## 使い方

```bash
cd comfy-h3-vast

# T2Vを1本（公式サンプルのプロンプト）
VASTAI=../.venv/bin/vastai bash run.sh t2v

# T2V・公式I2V・自作画像I2Vを1セッションでまとめて（おすすめ）
VASTAI=../.venv/bin/vastai \
I2V_IMAGE=自分の画像.jpg I2V_PROMPT=プロンプト.txt \
bash run.sh t2v i2v i2v-custom
```

モードは次の3つです。引数を省略すると `t2v` だけ実行します。

| モード | 内容 |
|---|---|
| `t2v` | 公式T2Vワークフロー（864×480・約5秒） |
| `i2v` | 公式I2Vワークフロー（公式のサンプル画像を使用） |
| `i2v-custom` | 自分の画像とプロンプトでI2V（`I2V_IMAGE` と `I2V_PROMPT` が必須） |

1セッションの固定費（起動・セットアップ・約48GBのモデルDL）が費用の大半なので、何本かまとめて実行するほど1本あたりが安くなります。

プロンプトはUTF-8のテキストファイルで渡してください。

## 結果

`runs/vast-<日時>/` にまとまります。

| ファイル | 内容 |
|---|---|
| `run.log` | 実行ログ |
| `timeline.jsonl` | 段階ごとの時刻 |
| `cost.json` | 段階別の秒数、生成の実行秒数、時間課金・転送料金の計算値 |
| `<モード>/` | 生成した動画など（SHA-256をMac側で照合済み） |

`cost.json` の金額は計算値です（時間課金は時間単価×経過秒数、転送はNICのカウンタ×転送単価）。実際の請求はVast.aiのBilling画面で確認してください。

## 環境変数

| 変数 | 既定値 | 意味 |
|---|---|---|
| `VASTAI` | `vastai` | Vast CLIのパス |
| `VAST_QUERY` | 下記参照 | offerの検索条件 |
| `VAST_IMAGE` | `vastai/base-image:cuda-12.8.1-auto` | インスタンスのイメージ |
| `VAST_DISK` | `120` | ディスク容量（GB） |
| `MAX_MINUTES` | `120` | セッション全体の上限（分）。超えたら破棄 |
| `BOOT_MINUTES` | `15` | この時間内に起動しなければあきらめて破棄 |
| `EST_HOURS` | `0.25` | ホスト選定に使う想定時間 |
| `EST_DOWNLOAD_GB` | `52` | ホスト選定に使う想定ダウンロード量 |
| `SSH_KEY` | `~/.ssh/vast_h3` | SSH秘密鍵（`.pub` も必要） |
| `REMOTE_BASE` | `/root/h3work` | インスタンス内の作業フォルダ |
| `I2V_IMAGE` / `I2V_PROMPT` | なし | `i2v-custom` 用の画像とプロンプトファイル |
| `I2V_WIDTH` / `I2V_HEIGHT` / `I2V_SECONDS` | `512` / `672` / `5` | `i2v-custom` の解像度と秒数 |

`VAST_QUERY` の既定値は次のとおりです。

```
reliability>0.99 num_gpus=1 gpu_name=RTX_4090 inet_down>=1000 disk_space>=120 cpu_ram>=120 geolocation notin [CN,RU,KP,IR]
```

ホストは、この条件に合うofferの中から「時間単価×`EST_HOURS` ＋ 転送単価×`EST_DOWNLOAD_GB`」がいちばん小さいものを選びます。

## ⚠️ ライセンスとホストの所在地

MiniMax H3 Community Licenseには、対象地域から除外されている国・地域があります。GPUを借りる所在地が論点になる可能性があるため、**利用前にライセンス本文を確認し、条件に合う所在地を `VAST_QUERY` の `geolocation` で指定してください。**

日本のホストだけに絞る例です。

```bash
VAST_QUERY='reliability>0.99 num_gpus=1 gpu_name=RTX_4090 inet_down>=1000 disk_space>=120 cpu_ram>=120 geolocation=JP' \
VASTAI=../.venv/bin/vastai bash run.sh t2v
```

候補が0件のときは、条件を緩めずに在庫が出るのを待つのがおすすめです。

## 課金が残らないための仕組み

1. **終了時の `trap`**：成功・エラー・Ctrl+Cのどれで終わっても `destroy` を実行します（失敗したら間隔をあけて最大4回リトライ）。
2. **Mac側のウォッチドッグ**：`MAX_MINUTES` を過ぎたら、スクリプトを止めてインスタンスを直接破棄します。
3. **インスタンス内の自己破棄**：`MAX_MINUTES`＋10分で、インスタンスが自分自身を破棄します（Macのスリープや切断への保険）。

最後に `vastai show instances` で、インスタンスが残っていないことを確認します。

注意点：

- 3の自己破棄は、実際に発動したことはまだありません（Mac切断時の動作は未検証）。長時間放置した場合は、Vast.aiのダッシュボードでインスタンスが残っていないか確認してください。
- Vast.aiはクレジットが0ドルになってもインスタンスを破棄せず、停止するだけです（ストレージ料金は続きます）。
- カードを登録すると自動チャージ（Auto Top-Up）が有効になります。必要に応じてBilling画面で設定を見直してください。

## うまくいかないとき

| 症状 | 対処 |
|---|---|
| `Missing: vastai` / `jq` / `rsync` | 準備の手順でツールを入れる。`vastai` は `VASTAI` でパスを指定 |
| `Missing SSH key` | `~/.ssh/vast_h3` と `.pub` を作るか、`SSH_KEY` で指定 |
| offerが見つからない | `VAST_QUERY` の条件に合う在庫がない。時間をおいて再実行 |
| 起動しない（`loading` のまま） | `BOOT_MINUTES` を過ぎると自動で破棄して終了します。再実行でほかのホストが選ばれます |
| 途中で失敗した | `runs/vast-<日時>/run.log` を確認。インスタンスは自動で破棄されます |

GPUはRTX 4090（VRAM 24GB）・ホストRAM 120GB以上で動作確認しています。それ以外のGPUやRAMの少ないホストは未検証です。

## 上級者向け：インスタンス内で個別に実行する

`run.sh` を使わずに、借りたインスタンスの中で手動実行することもできます（Linux + NVIDIA GPU用）。

```bash
export H3_ROOT=/root/h3work/h3       # vastai/base-image には /workspace がないため
bash setup.sh                         # ComfyUI・PyTorch・依存の導入
$H3_ROOT/venv/bin/python h3.py models --comfy-dir $H3_ROOT/ComfyUI --download   # モデル取得
bash start.sh                         # ComfyUI起動（このターミナルは専有されます）

# 別のターミナルで
python3 h3.py official                # 公式ワークフローとサンプル画像の取得
$H3_ROOT/venv/bin/python h3.py run --mode t2v --run-dir runs/t2v --submit
```

`h3.py` のサブコマンドは `python3 h3.py --help` で確認できます。`models` と `run` は、`--download` や `--submit` を付けない限りダウンロードや生成を行わないので、Macでも内容確認に使えます（`run` は先に `python3 h3.py official` が必要です）。

**手動で作ったインスタンスは自動で破棄されません。** 終わったら必ず `vastai destroy instance <インスタンスID>` を実行してください。

## 使用しているもの

- [ComfyUI](https://github.com/Comfy-Org/ComfyUI)（GPL-3.0）
- [ComfyUI workflow templates](https://github.com/Comfy-Org/workflow_templates)
- [MiniMax H3（Comfy-Org/MiniMax-H3）](https://huggingface.co/Comfy-Org/MiniMax-H3)、[lightx2v/Minimax-h3-Turbo](https://huggingface.co/lightx2v/Minimax-h3-Turbo)

モデルとテンプレートは実行時にそれぞれの配布元から取得します。このリポジトリには含まれていません。各ライセンスに従ってご利用ください。
