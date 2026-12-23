import { createLibrary, defineComponent } from '@openuidev/react-lang'
import { z } from 'zod/v4'
import { ChevronRight, Network } from 'lucide-react'
import type { Block } from '../api/types'
import { renderBlock } from '../components/AnswerView'
import { useAnswerActions } from './context'

function BlockLeaf({ block }: { block: Block }) {
  const { citations, onCitation, onAsk, filter, onFilterChange } = useAnswerActions()
  return (
    <>
      {renderBlock(block, 0, citations, onCitation, onAsk, filter ?? null, onFilterChange)}
    </>
  )
}

const metricSchema = z.object({
  label: z.string(),
  value: z.string(),
  unit: z.string().optional(),
  delta: z.string().optional(),
  trend: z.enum(['up', 'down', 'flat']).optional(),
  period: z.string().optional(),
  target: z.string().optional(),
  progress: z.number().optional(),
  refs: z.array(z.string()).optional(),
})

const layoutTemplateSchema = z.enum(['overview', 'comparison', 'investigation', 'report'])

const chartTypeSchema = z.enum([
  'bar', 'horizontalBar', 'line', 'area', 'donut', 'pie',
  'stackedBar', 'groupedBar', 'scatter', 'radar', 'heatmap', 'funnel', 'gauge',
])

const chartSpecSchema = z.object({
  type: chartTypeSchema,
  title: z.string().optional(),
  categories: z.array(z.string()),
  series: z.array(
    z.object({
      name: z.string(),
      data: z.array(z.number()),
    }),
  ),
  unit: z.string().optional(),
  horizontal: z.boolean().optional(),
  refs: z.array(z.string()).optional(),
  chartOptions: z.array(z.object({ type: chartTypeSchema, label: z.string() })).optional(),
  items: z.array(z.object({ name: z.string(), value: z.number() })).optional(),
  points: z.array(z.object({ name: z.string().optional(), x: z.number(), y: z.number() })).optional(),
  heatmap: z.any().optional(),
  gauge: z.any().optional(),
})

const tableSpecSchema = z.object({
  title: z.string().optional(),
  columns: z.array(z.string()),
  rows: z.array(z.array(z.union([z.string(), z.number()]))),
  refs: z.array(z.string()).optional(),
})

const clarifyOptionSchema = z.object({
  label: z.string(),
  value: z.string(),
  description: z.string().optional(),
})

const Headline = defineComponent({
  name: 'Headline',
  description: '回答的主结论句，可以包含 [[c1]] 形式的引用标记。',
  props: z.object({
    text: z.string().describe('主结论，可含 [[c1]] 引用标记'),
  }),
  component: ({ props }) => <BlockLeaf block={{ type: 'headline', text: props.text }} />,
})

const Metrics = defineComponent({
  name: 'Metrics',
  description: '一组并排的关键指标卡，每个指标包含 label、value，可选 unit/delta/trend/refs。',
  props: z.object({
    items: z.array(metricSchema),
  }),
  component: ({ props }) => <BlockLeaf block={{ type: 'metrics', items: props.items }} />,
})

const Paragraph = defineComponent({
  name: 'Paragraph',
  description: '解释性段落，可以包含 [[c1]] 引用标记；refs 是展示在段末的引用 id 数组。',
  props: z.object({
    text: z.string(),
    refs: z.array(z.string()).optional(),
  }),
  component: ({ props }) => (
    <BlockLeaf block={{ type: 'paragraph', text: props.text, refs: props.refs }} />
  ),
})

const textSegmentSchema = z.object({
  text: z.string(),
  bold: z.boolean().optional(),
})

const RichParagraph = defineComponent({
  name: 'RichParagraph',
  description: '带行内加粗的段落；segments 来自模型回答中的 **重点** 标记。',
  props: z.object({
    segments: z.array(textSegmentSchema),
    refs: z.array(z.string()).optional(),
  }),
  component: ({ props }) => (
    <BlockLeaf
      block={{
        type: 'paragraph',
        text: props.segments.map((segment) => segment.text).join(''),
        segments: props.segments,
        refs: props.refs,
      }}
    />
  ),
})

const Subheading = defineComponent({
  name: 'Subheading',
  description: '小标题：用于分段，字号只比正文略大，不使用大标题样式。',
  props: z.object({
    text: z.string(),
    level: z.number().optional(),
    refs: z.array(z.string()).optional(),
  }),
  component: ({ props }) => (
    <BlockLeaf
      block={{
        type: 'subheading',
        text: props.text,
        level: props.level || 2,
        refs: props.refs,
      }}
    />
  ),
})

const ChartBlock = defineComponent({
  name: 'ChartBlock',
  description: '柱状图或折线图。spec 包含 type/title/categories/series/unit/horizontal。',
  props: z.object({
    spec: chartSpecSchema,
  }),
  component: ({ props }) => <BlockLeaf block={{ type: 'chart', spec: props.spec }} />,
})

const TableBlock = defineComponent({
  name: 'TableBlock',
  description: '数据表格。spec 包含 title/columns/rows。',
  props: z.object({
    spec: tableSpecSchema,
  }),
  component: ({ props }) => <BlockLeaf block={{ type: 'table', spec: props.spec }} />,
})

const Caveat = defineComponent({
  name: 'Caveat',
  description: '口径、敏感数据或限制说明；title 为空字符串时只显示正文。',
  props: z.object({
    text: z.string(),
    title: z.string(),
    refs: z.array(z.string()).optional(),
  }),
  component: ({ props }) => (
    <BlockLeaf
      block={{
        type: 'caveat',
        text: props.text,
        title: props.title || undefined,
        refs: props.refs,
      }}
    />
  ),
})

const Clarify = defineComponent({
  name: 'Clarify',
  description: '当问题有歧义时，让用户从 2–4 个选项中选择；点击选项继续追问。',
  props: z.object({
    question: z.string(),
    options: z.array(clarifyOptionSchema),
  }),
  component: ({ props }) => (
    <BlockLeaf
      block={{ type: 'clarify', question: props.question, options: props.options }}
    />
  ),
})

const Chips = defineComponent({
  name: 'Chips',
  description: '一组可点击的短建议或标签。',
  props: z.object({
    items: z.array(z.string()),
    refs: z.array(z.string()).optional(),
  }),
  component: ({ props }) => (
    <BlockLeaf block={{ type: 'chips', items: props.items, refs: props.refs }} />
  ),
})

function GraphMiniView({ title }: { title?: string }) {
  const { graph, onOpenGraph } = useAnswerActions()
  if (!graph || !graph.center) return null
  const nodes = (graph.nodes || [])
    .filter((node) => node.id !== graph.center.id)
    .slice(0, 5)
  const nodeCount = graph.stats?.nodes ?? graph.nodes?.length ?? 0
  const edgeCount = graph.stats?.edges ?? graph.edges?.length ?? 0
  return (
    <section className="openui-graph-mini" aria-label="实体关系概览">
      <header>
        <span>
          <Network size={13} aria-hidden="true" />
          {title || '实体关系'}
        </span>
        <small>
          {nodeCount} 节点 · {edgeCount} 关系
        </small>
      </header>
      <div className="openui-graph-center">
        <strong>{graph.center.label}</strong>
        {(graph.center.typeLabel || graph.center.type) && (
          <span>{graph.center.typeLabel || graph.center.type}</span>
        )}
      </div>
      {nodes.length > 0 && (
        <div className="openui-graph-neighbors">
          {nodes.map((node) => (
            <span key={node.id} className="openui-graph-node">
              {node.label}
              {(node.typeLabel || node.type) && (
                <small>{node.typeLabel || node.type}</small>
              )}
            </span>
          ))}
        </div>
      )}
      {onOpenGraph && (
        <button type="button" className="text-action" onClick={onOpenGraph}>
          查看完整图谱 <ChevronRight size={12} aria-hidden="true" />
        </button>
      )}
    </section>
  )
}

const GraphMini = defineComponent({
  name: 'GraphMini',
  description: '实体关系缩略图：展示当前回答关联的图谱中心实体与邻接节点，可点击打开右侧图谱。',
  props: z.object({
    title: z.string().optional(),
  }),
  component: ({ props }) => <GraphMiniView title={props.title} />,
})

const progressItemSchema = z.object({
  label: z.string(),
  budget: z.number(),
  actual: z.number(),
  rate: z.number().optional(),
})

const ProgressBlock = defineComponent({
  name: 'ProgressBlock',
  description: '预算/进度执行块：列预算、实际、执行率和偏差，适用于部门预算执行等场景。',
  props: z.object({
    spec: z.object({
      title: z.string().optional(),
      items: z.array(progressItemSchema),
      unit: z.string().optional(),
      refs: z.array(z.string()).optional(),
    }),
  }),
  component: ({ props }) => (
    <BlockLeaf
      block={{
        type: 'progress',
        title: props.spec.title || undefined,
        items: props.spec.items,
        unit: props.spec.unit || undefined,
        refs: props.spec.refs,
      }}
    />
  ),
})

function FollowUpsView({ items }: { items: string[] }) {
  const { onAsk } = useAnswerActions()
  if (!items.length) return null
  return (
    <div className="follow-ups openui-follow-ups">
      <span className="follow-label">继续追问</span>
      <div className="follow-list">
        {items.map((question) => (
          <button
            type="button"
            className="follow-chip"
            key={question}
            onClick={() => onAsk(question)}
          >
            {question}
          </button>
        ))}
      </div>
    </div>
  )
}

const FollowUps = defineComponent({
  name: 'FollowUps',
  description: '追问建议块：一组可点击的继续追问问题。',
  props: z.object({
    items: z.array(z.string()),
  }),
  component: ({ props }) => <FollowUpsView items={props.items} />,
})

function SectionNavView({ items }: { items: string[] }) {
  if (!items.length) return null
  return (
    <nav className="answer-section-nav" aria-label="回答章节">
      <span>章节</span>
      <div className="section-nav-list">
        {items.map((title) => (
          <button
            key={title}
            type="button"
            className="section-nav-chip"
            onClick={(event) => {
              const root = event.currentTarget.closest('.answer')
              if (!root) return
              const headings = Array.from(root.querySelectorAll('.answer-subheading'))
              const target = headings.find((el) => (el.textContent || '').trim() === title)
              if (target instanceof HTMLElement) {
                target.scrollIntoView({ behavior: 'smooth', block: 'center' })
              }
            }}
          >
            {title}
          </button>
        ))}
      </div>
    </nav>
  )
}

const SectionNav = defineComponent({
  name: 'SectionNav',
  description: '长回答的章节导航块：按小标题列出章节，点击定位到对应段落。',
  props: z.object({
    items: z.array(z.string()),
  }),
  component: ({ props }) => <SectionNavView items={props.items} />,
})

const AnswerLayout = defineComponent({
  name: 'AnswerLayout',
  description: '答案体的根容器，按顺序渲染若干内容块，并支持受控布局模板。',
  props: z.object({
    blocks: z.array(
      z.union([
        Headline.ref,
        Subheading.ref,
        Metrics.ref,
        Paragraph.ref,
        RichParagraph.ref,
        ChartBlock.ref,
        TableBlock.ref,
        Caveat.ref,
        Clarify.ref,
        Chips.ref,
        ProgressBlock.ref,
        SectionNav.ref,
        FollowUps.ref,
        GraphMini.ref,
      ]),
    ),
    template: layoutTemplateSchema.optional(),
  }),
  component: ({ props, renderNode }) => (
    <div className={`openui-template tpl-${props.template || 'report'}`}>
      <div className="openui-blocks">{renderNode(props.blocks)}</div>
    </div>
  ),
})

export const v5Library = createLibrary({
  id: 'v5-experience',
  root: 'AnswerLayout',
  components: [
    AnswerLayout,
    Headline,
    Subheading,
    Metrics,
    Paragraph,
    RichParagraph,
    ChartBlock,
    TableBlock,
    Caveat,
    Clarify,
    Chips,
    ProgressBlock,
    SectionNav,
    FollowUps,
    GraphMini,
  ],
  componentGroups: [
    {
      name: '答案体',
      components: ['AnswerLayout', 'Headline', 'Subheading', 'Metrics', 'Paragraph', 'RichParagraph', 'ChartBlock', 'TableBlock', 'Caveat', 'Clarify', 'Chips', 'ProgressBlock', 'SectionNav', 'FollowUps', 'GraphMini'],
      notes: [
        '- root 必须写成 AnswerLayout([b1, b2, ...])。',
        '- 每个内容块单独一行定义，按展示顺序被 root 引用。',
        '- 数字、引用 id、状态只能来自服务端 AgentResult，禁止自行生成。',
      ],
    },
  ],
})

export function buildV5OpenUISystemPrompt(): string {
  return v5Library.prompt({
    preamble:
      '你是 V5 知识工作台的界面编排器。把服务端已经核对过的事实编排成 OpenUI Lang，不要生成新数字、新引用或权限状态。',
    additionalRules: [
      'root 必须是 AnswerLayout([...])。',
      '数字、引用、单位、状态只能来自服务端结果；不得补充或改写。',
      '引用 id 使用 [[c1]] 形式写在文本里，或放进 refs 数组。',
      '权限不足（denied）时不要生成图表、指标或数字。',
    ],
    examples: [
      'root = AnswerLayout([b1, b2])\nb1 = Headline("2026 Q3 营收 4,964.5 万元[[c1]]")\nb2 = Paragraph("增长主要由解决方案拉动。", ["c2"])',
    ],
    toolCalls: false,
    bindings: false,
    builtinFunctions: false,
  })
}
