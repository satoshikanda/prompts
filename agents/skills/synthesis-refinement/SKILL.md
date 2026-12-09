---
name: synthesis-refinement
description: 複雑な統合、長文・断片的・矛盾する資料の統合、または横断変更の整合性・副作用の検証に使う。単純編集や決定的な確認には使わない。
---

# Synthesis Refinement

複雑な統合や横断的な修正で、具体的な根拠と抽象的な構造を一度往復し、見落としと局所最適を減らす。思考手順自体を成果物へ露出せず、原典・code・test・runtimeへ戻って確認する。必要な独立作業は`$delegation-gate`で利益とoverheadを検討して委譲し、自動spawnしません。

異なる記録や経路の照合で結論・修正範囲が変わりうるなら、明らかな矛盾が出るまで待たない。一致する報告も同じ元データの写しなら、独立した裏付けとは数えない。途中で別の根拠が必要と分かった場合も、ここで合流する。単一の根拠で十分ならそのまま進める。

## Workflow

1. **Concrete inventory**
   - 観測済みの事実、制約、不一致、変更箇所、呼び出し元を列挙する。
   - `observed`、`inferred`、`unconfirmed`を混同しない。
   - 認識ノイズ、重複、局所feedbackをそのまま全体事実へ一般化しない。
2. **Abstract structure**
   - 共通するinvariant、責務、状態遷移、因果、論旨、またはroot causeを必要最小限に抽出する。
   - sourceで裏付けられない一般則や、将来要件のための抽象化を追加しない。
3. **Concrete reapplication**
   - 抽出した構造をaffected scopeの各経路、境界条件、成果物セクションへ戻す。
   - 局所feedbackで指摘されなかった同型箇所も確認する。
   - 分析、禁止事項、review commentを最終成果物へ混入させない。
4. **External verification**
   - 原典、symbol/caller検索、test、型検査、build、runtime evidenceなどtaskに適した根拠で再確認する。
   - 欠落、過剰一般化、既存挙動の回帰、新しい不一致を検査する。
   - 自己評価だけで完了を宣言しない。

## Task adaptations

- **Long or noisy synthesis:** 出来事・主張・反応を抽出し、全体構造へ整理してから、根拠へ戻って事実・推測・将来像を区別した成果物へ再構成する。
- **Correction and side effects:** diff・失敗例・callersから守るべきcontractを抽出し、並行実行、失敗、境界値、別経路を含むaffected scopeへ戻ってregressionを確認する。
- **Review and diagnosis:** 個別症状を共通原因へまとめ、各観測へ再適用する。説明可能な仮説と確認済み原因を区別する。
- **Design and planning:** 具体要件と運用制約から責務・境界を抽出し、実装可能なinterface、失敗時挙動、検証条件へ戻す。

## Stop rule

既定は一往復とする。追加の往復は、新しい根拠または未解消のmaterialな不一致がある場合だけ行う。変更・失敗・gapがない限り、同じ全文読解やtestを反復しない。単純な修正、明確な単一source、決定的な検査で十分な作業へ儀式として適用しない。
