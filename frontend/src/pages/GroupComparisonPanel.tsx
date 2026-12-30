/** 组间比较结果面板（T-FEAT）：结局比较表 + SMD 均衡性 + 亚组 + 图表。 */

import { Alert, Card, Space, Table, Tag, Typography } from "antd";
import { useTranslation } from "react-i18next";
import {
  type ChartAsset,
  type GroupComparisonPayload,
  type GcOutcome,
  type GcSmdRow,
  type GcSubgroup,
} from "../api";
import ChartPanel from "../components/ChartPanel";
import { buildPanels } from "../chartOptions";

const { Text } = Typography;

function fmtP(p: number | null | undefined): string {
  if (p === null || p === undefined) return "—";
  return p < 0.001 ? "<0.001" : p.toFixed(3);
}

function fmtNum(v: number | null | undefined, digits = 2): string {
  return v === null || v === undefined ? "—" : v.toFixed(digits);
}

function OutcomeTable({ outcomes, levels }: { outcomes: GcOutcome[]; levels: string[] }) {
  const { t } = useTranslation();
  const columns = [
    {
      title: t("gc.outcome"),
      dataIndex: "column",
      key: "column",
      render: (v: string, r: GcOutcome) => (
        <span>
          {r.primary && <Tag color="blue">{t("gc.primary")}</Tag>}
          <Text strong={r.primary}>{v}</Text>
        </span>
      ),
    },
    {
      title: t("gc.byGroup"),
      key: "stats",
      render: (_: unknown, r: GcOutcome) => (
        <div>
          {levels.map((lv) => {
            const s = r.group_stats[lv];
            if (!s) return null;
            return (
              <div key={lv}>
                <Text type="secondary">{lv}：</Text>
                {r.kind === "continuous"
                  ? s.q1 !== undefined
                    ? `${t("gc.median")} ${fmtNum(s.median)} (${fmtNum(s.q1)}–${fmtNum(s.q3)})`
                    : `${fmtNum(s.mean)} ± ${fmtNum(s.sd)}`
                  : `${s.events ?? 0}/${s.n} (${((s.rate ?? 0) * 100).toFixed(1)}%)`}
                <Text type="secondary">, n={s.n}</Text>
              </div>
            );
          })}
        </div>
      ),
    },
    { title: t("gc.test"), dataIndex: "test", key: "test" },
    {
      title: t("gc.effect"),
      key: "effect",
      render: (_: unknown, r: GcOutcome) => (
        <div>
          <div>{r.effect.label}</div>
          {r.adjusted ? (
            <div>
              <Tag color="geekblue">{t("gc.adjusted")}</Tag>
              {r.adjusted.measure}={fmtNum(r.adjusted.effect)} ({fmtNum(r.adjusted.ci_lower)}–
              {fmtNum(r.adjusted.ci_upper)}), p {fmtP(r.adjusted.p_value)}
              <Text type="secondary">
                {" "}
                ({r.adjusted.confounders.length} {t("gc.confounders")})
              </Text>
            </div>
          ) : r.adjusted_note ? (
            <Text type="secondary" style={{ fontSize: 12 }}>
              {r.adjusted_note}
            </Text>
          ) : null}
        </div>
      ),
    },
    {
      title: "p",
      key: "p",
      render: (_: unknown, r: GcOutcome) => fmtP(r.p_value),
    },
    {
      title: t("gc.pAdjusted"),
      key: "padj",
      render: (_: unknown, r: GcOutcome) => (
        <span>
          {fmtP(r.p_adjusted)}
          {r.correction && r.correction !== "none（单检验）" ? (
            <Text type="secondary" style={{ fontSize: 11 }}>
              {" "}
              ({r.correction.toUpperCase()})
            </Text>
          ) : null}
        </span>
      ),
    },
  ];
  return (
    <Table
      size="small"
      columns={columns}
      dataSource={outcomes}
      rowKey="column"
      pagination={false}
      bordered
    />
  );
}

function SmdTable({ rows }: { rows: GcSmdRow[] }) {
  const { t } = useTranslation();
  return (
    <Table
      size="small"
      dataSource={rows}
      rowKey="variable"
      pagination={false}
      bordered
      columns={[
        { title: t("gc.variable"), dataIndex: "variable", key: "variable" },
        {
          title: "SMD",
          key: "smd",
          render: (_: unknown, r: GcSmdRow) =>
            r.smd === null ? "—" : r.smd.toFixed(3),
        },
        {
          title: t("gc.balance"),
          key: "b",
          render: (_: unknown, r: GcSmdRow) =>
            r.smd === null ? (
              <Text type="secondary">—</Text>
            ) : r.imbalanced ? (
              <Tag color="red">{t("gc.imbalanced")}</Tag>
            ) : (
              <Tag color="green">{t("gc.balanced")}</Tag>
            ),
        },
      ]}
    />
  );
}

function SubgroupTable({ groups }: { groups: GcSubgroup[] }) {
  const { t } = useTranslation();
  const rows = groups.flatMap((g, gi) =>
    g.levels.map((lv, li) => ({
      ...lv,
      variable: g.variable,
      outcome: g.outcome ?? "",
      interaction_p: g.interaction_p,
      _key: `${gi}-${li}`,
    })),
  );
  return (
    <Table
      size="small"
      dataSource={rows}
      rowKey="_key"
      pagination={false}
      bordered
      columns={[
        ...(rows.some((r) => r.outcome)
          ? [{ title: t("gc.outcome"), dataIndex: "outcome", key: "o" }]
          : []),
        { title: t("gc.subgroupVar"), dataIndex: "variable", key: "v" },
        { title: t("gc.level"), dataIndex: "level", key: "l" },
        { title: "n", dataIndex: "n", key: "n" },
        {
          title: t("gc.effect"),
          key: "e",
          render: (_: unknown, r: (typeof rows)[number]) =>
            r.effect != null
              ? `${r.effect.toFixed(2)} (${fmtNum(r.ci_lower)}–${fmtNum(r.ci_upper)})`
              : (r.note ?? "—"),
        },
        {
          title: t("gc.pWithin"),
          key: "p",
          render: (_: unknown, r: (typeof rows)[number]) => fmtP(r.p_value),
        },
        {
          title: t("gc.pInteraction"),
          key: "pi",
          render: (_: unknown, r: (typeof rows)[number]) => fmtP(r.interaction_p),
        },
      ]}
    />
  );
}

export default function GroupComparisonPanel({
  gc,
  charts,
}: {
  gc: GroupComparisonPayload;
  charts: ChartAsset[];
}) {
  const { t } = useTranslation();
  const figs = charts.filter((c) => c.image_uri === null && c.kind !== "");
  return (
    <Space direction="vertical" size="middle" style={{ width: "100%" }}>
      <Alert
        type="info"
        showIcon
        message={t("gc.designBanner", {
          group: gc.group_col,
          levels: gc.group_levels.join(" vs "),
          n: gc.n_total,
        })}
        description={t("gc.designNote")}
      />
      {gc.warnings.length > 0 && (
        <Alert type="warning" showIcon message={t("gc.warnings")} description={gc.warnings.join("；")} />
      )}
      <Card title={t("gc.outcomesTitle")} size="small">
        <Text type="secondary" style={{ display: "block", marginBottom: 8 }}>
          {t("gc.correctionNote")}
        </Text>
        <OutcomeTable outcomes={gc.outcomes} levels={gc.group_levels} />
      </Card>
      <Card title={t("gc.smdTitle")} size="small">
        <SmdTable rows={gc.smd} />
      </Card>
      {gc.subgroup.length > 0 && (
        <Card title={t("gc.subgroupTitle")} size="small">
          <Alert type="warning" message={t("gc.subgroupNote")} style={{ marginBottom: 8 }} />
          <SubgroupTable groups={gc.subgroup} />
        </Card>
      )}
      {figs.length > 0 && (
        <Card title={t("gc.figuresTitle")} size="small">
          <Space direction="vertical" style={{ width: "100%" }}>
            {figs.flatMap((c, i) =>
              buildPanels(c, t).map((p, j) => (
                <div key={`${c.kind}-${i}-${j}`}>
                  <Text strong>
                    {t("gc.fig")} {i + 1} · {p.title}
                  </Text>
                  <ChartPanel option={p.option} height={p.height ?? 360} />
                </div>
              )),
            )}
          </Space>
        </Card>
      )}
    </Space>
  );
}
