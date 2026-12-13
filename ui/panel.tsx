// N.E.K.O Hosted TSX 面板：云顶播报开关 + 实时状态。
//
// 运行时不是 React，是 N.E.K.O 自研的 VDOM。约定（照 neko_lol / lifekit 的
// 现役面板抄的，别自己发明）：
//
// * 组件、hooks、类型一律从 "@neko/plugin-ui" 导入，**不要** import npm 包。
// * 必须 default export 一个函数组件，收 props: PluginSurfaceProps<State>。
// * props.state 是 Python 侧 @ui.context(id="tft_settings") 的返回值。
// * props.api.call(actionId, payload) 返回信封，真正的结果在 .result 里。
// * surface 跑在 sandbox="allow-scripts"（无 allow-same-origin）的 iframe 里，
//   裸 fetch 会因不透明源被拒 —— 一切后端交互都必须走 props.api.call。
//
// 文案策略：**全部内联中文，不走 props.t()**。事件的中文名由 Python 侧
// _EVENT_LABELS 通过 context 的 label 字段下发，分组顺序也由 Python 侧
// event_groups 下发，TSX 不维护第二份分组表。
//
// 动作 set_announce / set_dry_run 都声明了 refresh_context=True，所以每次
// 调用成功后宿主会自动重拉 props.state —— 本地状态最终对齐服务端走这条路。

import {
  Alert,
  Card,
  Columns,
  Divider,
  Grid,
  KeyValue,
  Page,
  Stack,
  StatCard,
  StatusBadge,
  Switch,
  Tabs,
  Text,
  Tip,
  useEffect,
  useState,
} from "@neko/plugin-ui"
import type { PluginSurfaceProps } from "@neko/plugin-ui"

type EventToggle = {
  key: string
  label: string
  enabled: boolean
}

type EventGroup = {
  id: string
  title: string
  keys: string[]
}

type SettingsState = {
  events?: EventToggle[]
  event_groups?: EventGroup[]
  dry_run?: boolean
  show_prompt_in_chat?: boolean
  enabled?: boolean
  in_game?: boolean
  started?: boolean
  game_time?: string
  queue?: string
  guest?: string
  partner?: string
  portal?: string
  me_found?: boolean
  stats_path?: string
  meta_available?: boolean
  meta_generated_at?: string
  meta_auto_refresh?: boolean
  queued?: number
  score?: string
  instant_mode?: boolean
  window_seconds?: number
  normal_gap?: number
}

// props.api.call 解析成 { plugin_id, action_id, result }；这里把结果剥出来。
function unwrapActionResult(envelope: any): Record<string, any> {
  if (envelope && typeof envelope === "object") {
    if (envelope.result && typeof envelope.result === "object") return envelope.result
    return envelope
  }
  return {}
}

// 某组开关里开着几个 / 共几个。给卡片标题做摘要用。
function groupSummary(
  keys: string[],
  local: Record<string, boolean>,
  events: EventToggle[],
): string {
  const valid = keys.filter((k) => events.some((e) => e.key === k))
  const on = valid.filter((k) => local[k] !== false).length
  return on + " / " + valid.length + " 开"
}

export default function NekoTftSettingsPanel(props: PluginSurfaceProps<SettingsState>) {
  const state = props.state || {}
  const events = Array.isArray(state.events) ? state.events : []
  const groups = Array.isArray(state.event_groups) ? state.event_groups : []

  const [local, setLocal] = useState<Record<string, boolean>>({})
  const [busy, setBusy] = useState<Record<string, boolean>>({})
  const [dryRun, setDryRun] = useState(false)
  const [showPrompt, setShowPrompt] = useState(false)
  const [promptBusy, setPromptBusy] = useState(false)
  const [dryBusy, setDryBusy] = useState(false)
  const [error, setError] = useState("")

  // 用序列化签名做依赖，避免依赖对象引用（state 每次刷新都是新对象）。
  const signature = JSON.stringify({
    events: events.map((item) => [item.key, item.enabled !== false]),
    dry: !!state.dry_run,
    prompt: !!state.show_prompt_in_chat,
  })

  useEffect(() => {
    const next: Record<string, boolean> = {}
    for (const item of events) next[item.key] = item.enabled !== false
    setLocal(next)
    setDryRun(!!state.dry_run)
    setShowPrompt(!!state.show_prompt_in_chat)
  }, [signature])

  const toggleEvent = async (key: string, value: boolean) => {
    setLocal((prev) => ({ ...prev, [key]: value }))
    setBusy((prev) => ({ ...prev, [key]: true }))
    setError("")
    try {
      await props.api.call("set_announce", { event: key, enabled: value })
    } catch (exc: any) {
      // 失败就把开关翻回去，别让界面骗人。
      setLocal((prev) => ({ ...prev, [key]: !value }))
      setError(String((exc && exc.message) || exc))
    } finally {
      setBusy((prev) => ({ ...prev, [key]: false }))
    }
  }

  const toggleDryRun = async (value: boolean) => {
    setDryRun(value)
    setDryBusy(true)
    setError("")
    try {
      await props.api.call("set_dry_run", { enabled: value })
    } catch (exc: any) {
      setDryRun(!value)
      setError(String((exc && exc.message) || exc))
    } finally {
      setDryBusy(false)
    }
  }

  const toggleShowPrompt = async (value: boolean) => {
    setShowPrompt(value)
    setPromptBusy(true)
    setError("")
    try {
      await props.api.call("set_show_prompt_in_chat", { enabled: value })
    } catch (exc: any) {
      setShowPrompt(!value)
      setError(String((exc && exc.message) || exc))
    } finally {
      setPromptBusy(false)
    }
  }

  const renderSwitch = (key: string) => {
    const item = events.find((e) => e.key === key)
    if (!item) return null
    return (
      <Switch
        key={item.key}
        checked={local[item.key] !== false}
        label={item.label || item.key}
        disabled={!!busy[item.key]}
        onChange={(value) => toggleEvent(item.key, value)}
      />
    )
  }

  // 有分组就按分组渲染；拿不到分组时退回平铺，别让面板空白。
  const sections = groups.length
    ? groups
    : [{ id: "all", title: "播报开关", keys: events.map((e) => e.key) }]

  const totalOn = events.filter((e) => local[e.key] !== false).length

  const [tab, setTab] = useState("broadcast")
  const tabs = [
    { id: "broadcast", label: "播报开关" },
    { id: "runtime", label: "运行参数" },
  ]

  const statsHint = (() => {
    if (!state.in_game) return "不在对局中"
    if (!state.started) return "已读到文件，等对局开始…"
    if (!state.me_found) return "在局内，但没认出主人（只播全局事件）"
    return "数据就绪"
  })()

  return (
    <Page
      title={props.plugin.name}
      subtitle="选择猫娘要对哪些云顶事件开口。改动立即生效，并会写回配置。"
    >
      <Card title="当前状态">
        <Stack>
          <Grid cols={3}>
            <StatCard label="对局" value={state.in_game ? "进行中" : "未开始"} />
            <StatCard label="队列" value={state.queue || "—"} />
            <StatCard label="对局时间" value={state.game_time || "—"} />
          </Grid>
          <Grid cols={3}>
            <StatCard label="已开启播报" value={totalOn + " / " + events.length} />
            <StatCard label="数据源" value={state.in_game ? "文件" : "—"} />
            <StatCard label="排队中" value={String(state.queued ?? 0)} />
          </Grid>
          <StatusBadge
            tone={state.in_game && state.me_found ? "success" : "default"}
          >
            {statsHint}
          </StatusBadge>
          {state.score ? <Text>{state.score}</Text> : null}
        </Stack>
      </Card>

      <Tabs id="neko-tft-settings" items={tabs} activeId={tab} onChange={setTab}>
        {tab === "broadcast" ? (
          <Stack>
            <Tip>
              关掉的事件完全不会说话，连排队都不会。改动立即生效并写回配置。
            </Tip>
            {state.in_game && !state.me_found ? (
              <Alert tone="warning">
                没认出主人（玩家名和 activePlayer 对不上），个人数据不可用，
                只会播全局事件（开局、别人出局、定期小结）。
              </Alert>
            ) : null}
            <Columns fluid minWidth={280} gap={12}>
              {sections.map((group) => (
                <Card
                  key={group.id}
                  title={group.title + "　·　" + groupSummary(group.keys, local, events)}
                >
                  <Stack>{group.keys.map((key) => renderSwitch(key))}</Stack>
                </Card>
              ))}
            </Columns>

            <Card title="测试">
              <Stack>
                <Switch
                  checked={dryRun}
                  label="干跑（只写日志，不让猫娘开口）"
                  disabled={dryBusy}
                  onChange={toggleDryRun}
                />
                <Text>
                  调试事件识别时打开：完整走一遍识别和仲裁，但只在日志里留下痕迹。
                </Text>
                <Divider />
                <Switch
                  checked={showPrompt}
                  label="在聊天里显示提示文本"
                  disabled={promptBusy}
                  onChange={toggleShowPrompt}
                />
                <Text>
                  关掉（默认）时猫娘照样读到并带语音回应，只是聊天窗口里看不到
                  那段括号提示。想确认模型收到了什么，就打开这个。
                </Text>
              </Stack>
            </Card>
          </Stack>
        ) : null}

        {tab === "runtime" ? (
          <Stack>
            <Card title="节流">
              <Stack>
                <KeyValue
                  data={{
                    "投递方式": state.instant_mode === false
                      ? "按档位（见下）"
                      : "立即播报（默认）",
                    "常规档间隔": (state.normal_gap ?? 3) + " 秒",
                    "合并窗口": (state.window_seconds ?? 8) + " 秒",
                  }}
                />
                <Text>
                  立即播报打开时，每条事件一到就说，下面两个间隔参数不生效。
                  关掉立即播报后：常规档（开局、别人出局、血量告急）隔够间隔
                  就说；环境档（升星、定期小结）进窗口合并；关键档（自己出局、
                  对局结束、4/5 费三星）永远立刻说。
                </Text>
              </Stack>
            </Card>

            <Card title="链路">
              <KeyValue
                data={{
                  "开局嘉宾": state.guest || "—",
                  "队友": state.partner || "—",
                  "版本数据": state.meta_available
                    ? "已就绪（" + (state.meta_generated_at || "未知") + "）"
                    : "缺失",
                  "数据文件": state.stats_path || "—",
                  "已读到": state.in_game ? "是" : "否",
                  "认出主人": state.me_found ? "是" : "否",
                  "插件启用": state.enabled === false ? "否" : "是",
                  "干跑": dryRun ? "开" : "关",
                }}
              />
            </Card>

            <Card title="提示">
              <Text>
                数据来自云顶客户端落盘的本地统计文件（只读），没有等级/金币/回合号，
                所以本插件不播这些，也不会猜"这一回合打谁"。
                它只说文件里能确认的事实：血量、名次、阵容、升星、出局。
              </Text>
            </Card>
          </Stack>
        ) : null}
      </Tabs>

      {error ? <Alert tone="warning">{"设置失败：" + error}</Alert> : null}
    </Page>
  )
}
