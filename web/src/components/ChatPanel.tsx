import { useEffect, useRef, useState, type FormEvent } from 'react';
import { AIMotion, Button, Card, Eyebrow } from '@portfolio/porcelain-azure';
import { ApiClient, errorMessage, isCancelled } from '../api/client';
import type { Answer, DocumentRecord } from '../api/types';
import { Feedback } from './Feedback';
import { DocumentViewer } from './DocumentViewer';
import { MarkdownAnswer } from './MarkdownAnswer';
import { SourceDocuments } from './SourceDocuments';
interface Turn {
  id: number;
  question: string;
  result?: Answer;
  error?: string;
}
const suggestions = [
  { category: 'Compensation', question: 'What is the salary offered to me?' },
  {
    category: 'Company policy',
    question: 'How many PTO days are included in the employee handbook?',
  },
  { category: 'Security', question: 'Who has access to restricted security documents?' },
];
export function ChatPanel({
  api,
  onOpenDocuments,
  document,
  onClearScope,
  initialQuestion,
}: {
  api: ApiClient;
  onOpenDocuments: () => void;
  document?: DocumentRecord | null;
  onClearScope?: () => void;
  initialQuestion?: { text: string; id: number } | null;
}) {
  const [activeCitation, setActiveCitation] = useState<{ turn: number; marker: number } | null>(
    null,
  );
  const [sourcePreview, setSourcePreview] = useState<
    (Pick<DocumentRecord, 'id' | 'title'> & { page?: number | null }) | null
  >(null);
  const [question, setQuestion] = useState('');
  const [turns, setTurns] = useState<Turn[]>([]);
  const [busy, setBusy] = useState(false);
  const [validation, setValidation] = useState('');
  const pending = useRef(false);
  const sequence = useRef(0);
  const active = useRef<AbortController | null>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  useEffect(() => () => active.current?.abort(), []);
  useEffect(() => {
    if (initialQuestion) setQuestion(initialQuestion.text);
  }, [initialQuestion]);
  async function ask(event: FormEvent) {
    event.preventDefault();
    if (pending.current) return;
    const text = question.trim();
    if (!text) {
      setValidation('Enter a question about your documents.');
      input.current?.focus();
      return;
    }
    setValidation('');
    setActiveCitation(null);
    setSourcePreview(null);
    pending.current = true;
    setBusy(true);
    const id = ++sequence.current;
    setTurns((previous) => [...previous, { id, question: text }]);
    setQuestion('');
    active.current = new AbortController();
    try {
      const previousQuestions = turns
        .filter((turn) => turn.result)
        .slice(-5)
        .map((turn) => turn.question);
      const result = await api.ask(text, active.current.signal, document?.id, previousQuestions);
      setTurns((previous) => previous.map((turn) => (turn.id === id ? { ...turn, result } : turn)));
    } catch (error) {
      if (!isCancelled(error))
        setTurns((previous) =>
          previous.map((turn) => (turn.id === id ? { ...turn, error: errorMessage(error) } : turn)),
        );
    } finally {
      pending.current = false;
      if (!active.current?.signal.aborted) {
        setBusy(false);
        input.current?.focus();
      }
    }
  }
  const hasCitations = (turn: Turn) => {
    if (!turn.result) return false;
    const markers = new Set(
      [...turn.result.answer.matchAll(/(?<!!)\[(\d+)\](?!\()/g)].map((match) => Number(match[1])),
    );
    return turn.result.citations.some((citation, index) =>
      markers.has(citation.marker ?? index + 1),
    );
  };
  const sourceTurn =
    (activeCitation &&
      turns.find((turn) => turn.id === activeCitation.turn && hasCitations(turn))) ||
    [...turns].reverse().find(hasCitations);
  return (
    <section aria-labelledby="chat-heading">
      <div className="mb-6 flex flex-wrap items-end justify-between gap-3">
        <div>
          <Eyebrow>Question / Context / Understanding</Eyebrow>
          <h1 id="chat-heading" className="mt-2 text-3xl font-bold tracking-tight">
            Ask your{' '}
            <span className="font-editorial font-medium italic text-azure">documents.</span>
          </h1>
          <p className="mt-3 text-sm text-muted">
            {document
              ? `Searching only: ${document.title}`
              : 'Ask about your personal documents and company knowledge you can access.'}
          </p>
        </div>
        <Button
          variant="ghost"
          disabled={!turns.length || busy}
          onClick={() => {
            setTurns([]);
            setActiveCitation(null);
            setSourcePreview(null);
          }}
        >
          Clear conversation
        </Button>
      </div>
      {document && (
        <div className="mb-5 space-y-3">
          <Button variant="secondary" onClick={onClearScope}>
            Search all my documents
          </Button>
          <p className="text-xs leading-6 text-muted">
            Answers are limited to this file. To ask about another employee or document, switch
            files or search all your documents.
          </p>
        </div>
      )}
      {sourcePreview && (
        <DocumentViewer
          key={sourcePreview.id}
          api={api}
          document={sourcePreview}
          page={sourcePreview.page}
          onClose={() => setSourcePreview(null)}
        />
      )}
      <div
        className={`mx-auto grid items-start gap-6 ${sourceTurn ? 'max-w-6xl lg:grid-cols-[minmax(0,2fr)_minmax(280px,1fr)]' : 'max-w-4xl'}`}
      >
        <div className="min-w-0">
          {!turns.length ? (
            <Card className="mb-7 p-6 shadow-sm sm:p-7">
              <div className="grid items-center gap-3 sm:grid-cols-[1fr_150px]">
                <div>
                  <h2 className="text-lg font-bold">Start with a question.</h2>
                  <p className="mb-4 mt-3 max-w-md text-sm leading-6 text-muted">
                    Ask about your offer letter, appointment details, company policies or products.
                    Open the source documents to verify an answer.
                  </p>
                  <Button variant="secondary" onClick={onOpenDocuments}>
                    Open documents ↗
                  </Button>
                </div>
                <AIMotion kind="vectors" decorative className="hidden h-36 sm:block" />
              </div>
              <div className="mt-6 border-t border-line/50 pt-4">
                <p className="text-xs font-semibold uppercase tracking-wider text-muted">
                  Suggested questions
                </p>
                <div className="mt-3 grid gap-2.5 sm:grid-cols-3">
                  {suggestions.map((suggestion) => (
                    <button
                      key={suggestion.category}
                      type="button"
                      className="flex min-h-24 flex-col items-start justify-between gap-4 rounded-xl border border-line bg-soft/40 p-3.5 text-left text-xs transition hover:bg-soft focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-azure"
                      onClick={() => {
                        setQuestion(suggestion.question);
                        setValidation('');
                        input.current?.focus();
                      }}
                    >
                      <span className="font-semibold uppercase text-azure">
                        {suggestion.category}
                      </span>
                      <span className="font-semibold leading-5 text-ink">
                        {suggestion.question}
                      </span>
                    </button>
                  ))}
                </div>
              </div>
            </Card>
          ) : (
            <div
              className="mb-6 space-y-5"
              role="log"
              aria-label="Conversation"
              aria-live="polite"
              aria-relevant="additions text"
            >
              {turns.map((turn) => (
                <article key={turn.id} className="space-y-3">
                  <div className="ml-auto w-fit max-w-[min(85%,40rem)] break-words rounded-2xl border border-[#a9cbe8] bg-[#deefff] p-5">
                    <Eyebrow>Your question</Eyebrow>
                    <p className="mt-2 whitespace-pre-wrap text-sm">{turn.question}</p>
                  </div>
                  <Card className="mr-auto w-fit max-w-[min(85%,48rem)] break-words p-6">
                    <Eyebrow>
                      {turn.result?.answer_origin === 'assistant_context'
                        ? 'Assistant answer'
                        : 'Document answer'}
                    </Eyebrow>
                    {turn.result ? (
                      <>
                        <MarkdownAnswer
                          citations={turn.result.citations}
                          onCitation={(marker) => setActiveCitation({ turn: turn.id, marker })}
                        >
                          {turn.result.answer}
                        </MarkdownAnswer>
                      </>
                    ) : turn.error ? (
                      <div className="mt-3">
                        <Feedback error>{turn.error}</Feedback>
                      </div>
                    ) : (
                      <p className="mt-3 text-xs text-muted" role="status">
                        Preparing your answer…
                      </p>
                    )}
                  </Card>
                </article>
              ))}
            </div>
          )}
          <form
            onSubmit={ask}
            className="rounded-2xl border border-line bg-surface p-4 shadow-sm sm:p-6"
          >
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <label htmlFor="question" className="block text-xs font-semibold">
                Your question
              </label>
              <span className="text-xs text-muted">
                Press Enter to ask · Shift+Enter for new line
              </span>
            </div>
            <textarea
              ref={input}
              id="question"
              value={question}
              onChange={(event) => setQuestion(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                  event.preventDefault();
                  if (question.trim() && !busy) event.currentTarget.form?.requestSubmit();
                }
              }}
              maxLength={2000}
              rows={3}
              disabled={busy}
              placeholder="What would you like to know about your offer letter, PTO, or policies?"
              className="w-full resize-y rounded-xl border border-line bg-soft/25 p-4 text-sm text-ink placeholder:text-muted focus:border-azure focus:outline-2 focus:outline-offset-2 focus:outline-azure/40 disabled:opacity-60"
            />
            {validation && (
              <p role="alert" className="mt-2 text-xs text-[#883C3C]">
                {validation}
              </p>
            )}
            <div className="mt-3 flex flex-wrap items-center justify-between gap-4">
              <span className="text-[10px] text-muted">
                {question.length}/2000 · Answers can be mistaken; verify the sources.
              </span>
              <Button type="submit" loading={busy} disabled={!question.trim() || busy}>
                {busy ? 'Preparing answer…' : 'Ask question ↗'}
              </Button>
            </div>
          </form>
        </div>
        {sourceTurn?.result && (
          <aside aria-label="Source documents" className="min-w-0 lg:sticky lg:top-20">
            <Card className="p-6">
              <Eyebrow>Source documents</Eyebrow>
              <p className="mt-2 break-words text-xs leading-6 text-muted">
                Sources for: {sourceTurn.question}
              </p>
              <SourceDocuments
                key={sourceTurn.id}
                citations={sourceTurn.result.citations}
                answer={sourceTurn.result.answer}
                activation={activeCitation}
                activeMarker={
                  activeCitation?.turn === sourceTurn.id ? activeCitation.marker : undefined
                }
                onOpenSource={(source) =>
                  setSourcePreview({
                    id: source.document_id,
                    title: source.title,
                    page: source.page_start,
                  })
                }
              />
            </Card>
          </aside>
        )}
      </div>
    </section>
  );
}
