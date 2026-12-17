import { useState } from 'react'
import type { Citation } from '../api/types'

interface Props {
  citation: Citation
  index: number
  onOpen?: (id: string) => void
}

export function CitationChip({ citation, index, onOpen }: Props) {
  const [open, setOpen] = useState(false)

  return (
    <span
      className="cite-wrap"
      onMouseEnter={() => setOpen(true)}
      onMouseLeave={() => setOpen(false)}
    >
      <button
        type="button"
        className="cite-chip"
        aria-label={`查看来源 ${index}：${citation.title}`}
        onClick={(event) => {
          event.stopPropagation()
          onOpen?.(citation.id)
        }}
      >
        {index}
      </button>
      {open && (
        <span className="cite-pop" role="tooltip">
          <span className="cite-pop-title">{citation.title}</span>
          <span className="cite-pop-source">
            {citation.source}
            {citation.section ? ` · ${citation.section}` : ''}
          </span>
          {citation.snippet && <span className="cite-pop-snippet">{citation.snippet}</span>}
          {citation.rows != null && <span className="cite-pop-meta">{citation.rows} 行</span>}
        </span>
      )}
    </span>
  )
}
