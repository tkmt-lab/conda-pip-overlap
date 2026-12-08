# conda-pip-overlap — conda と pip が同じ名前を選んだときの配布前検査

0.1.0 ｜ 2026-12-09 ｜ DOI：公開時に付く

conda-lock の既知の挙動（#540・#813）を配る前に点検する道具。unified v1 ロックを1本読み、指定 platform の同じ prefix に入る conda と pip の名前対を返す。`--verify-files` を付けると、その対の配布物を取得し、共通の配置先にある通常ファイルのバイトを比較する。[#540](https://github.com/conda/conda-lock/issues/540)・[#813](https://github.com/conda/conda-lock/issues/813)

確認した2例では Pixi 0.85.0 は依存関係を解くときに conda 側の固定版を保ち、conda-pip-overlap は Pixi に移行せずに既存の conda-lock unified v1 ロックを環境作成前に静的に読んで同名の対を返す。

Python 3.12 の環境で、配布ディレクトリから次を実行する。

```sh
python3 -m venv /tmp/conda-pip-overlap-venv
. /tmp/conda-pip-overlap-venv/bin/activate
python3 -m pip install -r requirements.txt
demo=$(mktemp -d)
python3 -B examples/make_controls.py "$demo"
python3 -B conda_pip_overlap.py "$demo/positive/base.yml" --platform linux-64 --verify-files
```

この例では終了値2。JSON の `pairs[0].files` は `status="different"`、`shared=1` で、`differences` に配置先と両方の SHA-256 が1組ある。

## 自分のロックを読む

```sh
python3 -B conda_pip_overlap.py conda-lock.yml --platform linux-64
python3 -B conda_pip_overlap.py conda-lock.yml --platform linux-64 --verify-files
```

対象は main・非 optional の項。conda 名を固定対応表で PyPI 名へ引き、未掲載なら正規化した元名で照合する。1回の呼出しが1つの prefix に対応する。既定の名前検査はオフラインで動く。内容比較では対象の wheel と conda 配布物の SHA-256 をロックと照合し、導入せずに読む。

終了値0は対なし、2は名前対あり。終了値2だけでは名前が同じ別物を区別できない。JSON の各対の `files.status` を読む。`different` は共通配置先にバイト差あり、`identical` は共通配置先がありそのすべてで一致、`disjoint` は共通配置先なし。終了値3には入力を読めない場合と、対は検出したが配布物比較が `undetermined` になった場合がある。後者の理由は `files.artifacts` に入る。

## 主張

| 範囲 | 確かめたこと | 根拠 |
|---|---|---|
| 初回の8ロック・297レコード | 指定した環境で名前が対応したのは5対。 | [名前照合の集計](counts.tsv) |
| 開示3束の全宣言を読めた固有73ロック | 同時に選ばれた名前があるのは6本・59対。 | [名前照合の集計](counts.tsv) |
| 固定10ロックの linux-64 | 名前の対は14対。各対の既定検出と共通配置先のバイト差を記録した。 | [対別表](pairs.tsv) |
| #540 本文の onnx・コメント添付の torch・#813 本文の requests | 3例とも共通配置先にバイト差がある。各例の両版、件数、証人パス、その両 SHA-256 を収録した。 | [原例](originals.json) |
| conda-lock 4.1.0、micromamba 2.10.0、linux-64、既定の入れ直し | 通信・容量の条件内で判定できた8本中7本で conda 所有ファイルが変化した。pip の RECORD で帰属した同名対は延べ10対。 | [対別表](pairs.tsv) |

対別表ではロックの SHA-256 が識別子。共通配置先数と相異数は配布物の静的比較で数えた。導入時の書換え・消失は conda 段の後と pip 段の後で conda 所有の通常ファイルを比べた件数で、`.dist-info/` と `.pyc` を除く。「帰属なし消失」は所有者だけが判明したパスで、同名 RECORD の消失件数から除いた。空欄は未測定または対象なし。setuptools の行（SHA-256 の先頭 `170ff088`）は一回の観測。`f2c9301d` の行は通信条件外の参考。`da0ee473` は linux-64 に対がなく、導入観測は create 中の容量停止で欠測となった。[主張と根拠の対応](claims.json)

## 主張しないこと

10本の行は配布一式だけでは再現できない。元ロック・取得先一覧・導入時の生ログは収録していない。固定例からほかのロックでの割合やアプリケーションの動作は推定しない。静的比較の件数から、導入後に書き換わる件数は決まらない。

## 原例と対照の再現

Linux x86_64、Python 3.12、GNU sha256sum、上の仮想環境を使う。配布物を空のディレクトリに置いて `sh VERIFY` を実行する。最初に MANIFEST の各 SHA-256 を検査し、合成の内容差・同一・共有なし・別 platform・別 prefix を含む単体試験を実行する。続いて公開 issue 本文の改行を LF にそろえてロックのコードブロックを抽出し、添付はリンク先の元バイトを取得する。各ロックの SHA-256 を検査して両モードを実行し、元配布物の digest、名前と両版、共有・相異数、証人を照合する。torch の比較では約1.5 GB の conda 配布物と約0.67 GB の wheel を順に取得する。一時ディレクトリに十分な空きを用意する。すべて成功したときの終了値は0。[検査手順](VERIFY)・[取得と照合の実装](verify_originals.py)

## 謝辞と利用条件

conda-lock #540・#813 の投稿者は再現用の本文と添付ロックを、固定ロックの作成者は名前照合と導入観測の入力を提供した。conda-forge の名前対応表、conda-lock の v1 スキーマ、各配布物を提供した開発者に感謝する。AI は検査コードと文書の作成、既存記録の集計、コマンドの実行と照合に用いた。

コード・作成した表は MIT。固定表は conda-forge/conda-forge-bot-data の commit `15220ec4a8dfa38317a7f3e267996d3165078830`、スキーマは conda/conda-lock v4.1.0 に由来する。各表示・利用条件は同梱した。Python 依存は requirements.txt の指定版を取得する。[LICENSE](LICENSE)・[THIRD_PARTY.txt](THIRD_PARTY.txt)・[対応表の原版](https://github.com/conda-forge/conda-forge-bot-data/blob/15220ec4a8dfa38317a7f3e267996d3165078830/mappings/pypi/grayskull_pypi_mapping.json)・[スキーマの原版](https://github.com/conda/conda-lock/blob/v4.1.0/conda_lock/lockfile/v1/conda-lock-v1.schema.json)
