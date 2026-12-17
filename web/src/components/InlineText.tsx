import type { Citation } from '../api/types'
import { CitationChip } from './CitationChip'

interface Props {
  text: string
  citations: Citation[]
  onOpen?: (id: string) => void
}

export function RefChips({
  refs,
  citations,
  onOpen,
}: {
  refs?: string[]
  citations: Citation[]
  onOpen?: (id: string) => void
}) {
  if (!refs?.length) return null
  const items = citations
    .map((citation, index) => ({ citation, index: index + 1 }))
    .filter(({ citation }) => refs.includes(citation.id))
  if (!items.length) return null
  return (
    <span className="ref-chips">
      {items.map(({ citation, index }) => (
        <CitationChip
          key={citation.id}
          citation={citation}
          index={index}
          onOpen={onOpen}
        />
      ))}
    </span>
  )
}

export function InlineText({ text, citations, onOpen }: Props) {
  const parts = text.split(/(\[\[[^\]]+\]\])/g)
  return (
    <>
      {parts.map((part, i) => {
        const match = /^\[\[([^\]]+)\]\]$/.exec(part)
        if (match) {
          const id = match[1]
          const index = citations.findIndex((c) => c.id === id)
          if (index >= 0) {
            return (
              <CitationChip
                key={`${id}-${i}`}
                citation={citations[index]}
                index={index + 1}
                onOpen={onOpen}
              />
            )
          }
          return null
        }
        return <span key={i}>{part}</span>
      })}
    </>
  )
}
