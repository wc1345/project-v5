import { createLibrary, defineComponent } from '@openuidev/react-lang'
import { z } from 'zod/v4'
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
  refs: z.array(z.string()).optional(),
})

const chartSpecSchema = z.object({
  type: z.enum(['bar', 'line']),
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

const AnswerLayout = defineComponent({
  name: 'AnswerLayout',
  description: '答案体的根容器，按顺序渲染若干内容块。',
  props: z.object({
    blocks: z.array(
      z.union([
        Headline.ref,
        Metrics.ref,
        Paragraph.ref,
        ChartBlock.ref,
        TableBlock.ref,
        Caveat.ref,
        Clarify.ref,
        Chips.ref,
      ]),
    ),
  }),
  component: ({ props, renderNode }) => (
    <div className="openui-blocks">{renderNode(props.blocks)}</div>
  ),
})

export const v5Library = createLibrary({
  id: 'v5-experience',
  root: 'AnswerLayout',
  components: [
    AnswerLayout,
    Headline,
    Metrics,
    Paragraph,
    ChartBlock,
    TableBlock,
    Caveat,
    Clarify,
    Chips,
  ],
  componentGroups: [
    {
      name: '答案体',
      components: ['AnswerLayout', 'Headline', 'Metrics', 'Paragraph', 'ChartBlock', 'TableBlock', 'Caveat', 'Clarify', 'Chips'],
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
