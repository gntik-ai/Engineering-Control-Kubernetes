import { Alert, Badge, Button, Field, FieldLabel, Input, Link, Textarea } from '@gntik-ai/ui';
import { useEffect, useState } from 'react';
import { ApiError, apiUrl, postJson, useResource } from '../api';
import { Confirm } from '../confirm';
import { LoadError } from '../parts';
import { recordUrl } from '../router';
import { type Model, type Run, dollars, isAsking, some, whole } from './ChoiceRun';

interface Covering {
  id: string;
  kind: string;
  title: string;
  closed: boolean;
  project: string;
}
interface Capability {
  id: string;
  name: string;
  description: string;
  quote: string | null;
  source: 'you' | 'model' | 'record';
  state: 'proposed' | 'kept' | 'written';
  /** proposed: a model listed it and it waits; finished, planned, nothing or unknown: how it is covered. */
  where: 'proposed' | 'finished' | 'planned' | 'nothing' | 'unknown';
  coverage: {
    stands: 'agreed' | 'differ' | 'settled' | 'single';
    stale: boolean;
    covers: string;
    says: string;
    record: Covering | null;
    quote: { text: string; found: boolean } | null;
    reason: string | null;
    model: string | null;
    second: { model: string | null; says: string; record: Covering | null; reason: string | null } | null;
  } | null;
  written: { project: string; kind: string; id: string } | null;
}
interface Asking {
  to_ask: number;
  plan: { answer: Model | null; judge: Model | null; dollars: number | null; tokens: number };
  can_start: boolean;
  why_not: string | null;
  run: Run | null;
  failed: { id: string; detail: string }[];
}
interface Plan {
  service: string;
  by: string;
  capabilities: Capability[];
  counts: { total: number; finished: number; planned: number; nothing: number; unknown: number; proposed: number };
  readiness: number | null;
  listing: Asking;
  covering: Asking;
  steps: {
    step: string;
    title: string;
    text: string;
    in: string;
    state: 'open' | 'written' | 'dropped';
    written: { project: string; kind: string; id: string } | null;
  }[];
  others: { project: string; parts: number; records: number }[];
}

const said = (error: unknown) =>
  error instanceof ApiError ? error.message : 'The change could not be made. Try again.';
const WHERE: Record<Capability['where'], { says: string; tone: 'success' | 'info' | 'warning' | 'neutral' }> = {
  finished: { says: 'Covered by finished work', tone: 'success' },
  planned: { says: 'Covered by work that is planned', tone: 'info' },
  nothing: { says: 'Covered by nothing', tone: 'warning' },
  unknown: { says: 'Not known yet', tone: 'neutral' },
  proposed: { says: 'Listed by a model: keep it or drop it', tone: 'neutral' },
};

function Record({ row }: { row: Covering }) {
  return row.kind === 'epics' || row.kind === 'stories' ? (
    <Link href={recordUrl(row.project, row.kind, row.id)}>{row.title}</Link>
  ) : (
    <span className="text-foreground">{row.title}</span>
  );
}

/** One of the two runs of a plan: what it would ask, its button, and how it goes. */
function Asked({
  asking,
  doing,
  about,
  onStart,
  onControl,
}: {
  asking: Asking;
  doing: string;
  about: string;
  onStart: () => void;
  onControl: (action: 'stop' | 'resume' | 'end') => void;
}) {
  const run = asking.run;
  const live = run ? ['queued', 'running', 'paused', 'held'].includes(run.state) : false;
  const plan = asking.plan;
  return (
    <div className="flex flex-wrap items-center gap-2">
      {!live && asking.to_ask ? (
        <Button size="sm" variant="secondary" disabled={!asking.can_start} onClick={onStart}>
          {doing}
        </Button>
      ) : null}
      {!live && asking.to_ask ? (
        <span className="text-xs text-muted-foreground">
          {asking.why_not ??
            `${about} ${plan.answer?.model ?? 'A model'}${plan.judge ? ` and ${plan.judge.model}` : ''}, about ${
              plan.dollars === null ? 'a sum the account does not say' : dollars(plan.dollars)
            }.`}
        </span>
      ) : null}
      {live && run ? (
        <>
          <span className="text-foreground">
            A run is asking: {whole(run.done)} of {whole(run.total)}.
          </span>
          <Button size="sm" variant="secondary" onClick={() => onControl(isAsking(run) ? 'stop' : 'resume')}>
            {isAsking(run) ? 'Stop' : 'Resume'}
          </Button>
          <Button size="sm" variant="ghost" onClick={() => onControl('end')}>
            End the run
          </Button>
          {run.detail ? <span className="text-xs text-muted-foreground">{run.detail}</span> : null}
        </>
      ) : null}
      {asking.failed.length ? (
        <span className="text-xs text-muted-foreground">
          No answer the last time: {asking.failed[0]?.detail}. The next run asks again.
        </span>
      ) : null}
    </div>
  );
}

/**
 * The migration plan of one replacement: what the old service does, what of the replacing
 * project covers each capability, the steps every migration has, and who else names it.
 */
export function MigrationPlan({ project, id }: { project: string; id: string }) {
  const base = `projects/${encodeURIComponent(project)}/replacements/${id}/plan`;
  const [fast, setFast] = useState(false);
  const plan = useResource<Plan>(apiUrl(base), fast ? 4000 : 30000, { keepPreviousData: true });
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [adding, setAdding] = useState(false);
  const [starting, setStarting] = useState<'listing' | 'covering' | null>(null);
  const [proposing, setProposing] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const data = plan.data;
  useEffect(() => setFast(isAsking(data?.listing.run ?? null) || isAsking(data?.covering.run ?? null)), [data]);
  if (!data) return <LoadError resource={plan} />;
  const act = (path: string, body?: Record<string, unknown>) => {
    setProblem(null);
    return postJson(path, body)
      .then(() => plan.reload())
      .catch((error: unknown) => setProblem(said(error)));
  };
  const { counts } = data;
  const uncovered = data.capabilities.filter((cap) => cap.where === 'nothing');
  return (
    <div className="grid gap-2 rounded-lg border border-border p-3">
      <h3 className="font-medium text-foreground">The migration plan</h3>
      <p className="text-xs text-muted-foreground">
        What {data.service} does for the product, and what of {data.by} covers each of it. The list is yours: add to it,
        or have a model list what the documentation and the plan show, each with the passage that shows it. Two models
        of different makers then say which record of {data.by} covers each capability; what both find nothing for is
        proposed there as a User Story, once, where it waits for that project&rsquo;s own approval.
      </p>
      <LoadError resource={plan} />
      {problem ? <Alert tone="destructive" title={problem} onDismiss={() => setProblem(null)} /> : null}
      <p className="text-foreground">
        {counts.total
          ? `${whole(counts.finished)} of ${some(counts.total, 'capability is', 'capabilities are')} covered by finished work of ${data.by}${
              data.readiness === null ? '' : ` (${Math.round(data.readiness * 100)}%)`
            }; ${whole(counts.planned)} by work that is planned; ${whole(counts.nothing)} by nothing; ${whole(counts.unknown)} not known yet.`
          : `No capability of ${data.service} is on the list yet.`}
        {counts.proposed
          ? ` ${some(counts.proposed, 'capability a model listed waits', 'capabilities a model listed wait')} for you.`
          : ''}
      </p>
      <Asked
        asking={data.listing}
        doing={`List what ${data.service} does`}
        about="Asks"
        onStart={() => setStarting('listing')}
        onControl={(action) => void act(base + '/runs', { which: 'listing', action })}
      />
      <Asked
        asking={data.covering}
        doing={`Ask what covers ${data.covering.to_ask === 1 ? 'it' : `the ${whole(data.covering.to_ask)}`}`}
        about="Asks"
        onStart={() => setStarting('covering')}
        onControl={(action) => void act(base + '/runs', { which: 'covering', action })}
      />
      {counts.proposed > 1 ? (
        <div>
          <Button size="sm" variant="secondary" onClick={() => void act(base + '/capabilities', { action: 'keep' })}>
            Keep all {whole(counts.proposed)} a model listed
          </Button>
        </div>
      ) : null}
      {uncovered.length ? (
        <div>
          <Button size="sm" onClick={() => setProposing(true)}>
            Propose the {uncovered.length === 1 ? 'one' : whole(uncovered.length)} nothing covers in {data.by}
          </Button>
        </div>
      ) : null}
      <ul className="grid gap-1">
        {data.capabilities.map((cap) => (
          <li key={cap.id} className="grid gap-1 rounded-md border border-border p-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-medium text-foreground">{cap.name}</span>
              <Badge tone={WHERE[cap.where].tone} size="sm">
                {WHERE[cap.where].says}
              </Badge>
              {cap.coverage?.stands === 'differ' ? (
                <Badge tone="warning" size="sm">
                  The two models differ
                </Badge>
              ) : null}
              {cap.coverage?.stale ? (
                <Badge tone="neutral" size="sm">
                  The plan changed since: the next run asks again
                </Badge>
              ) : null}
              <span className="flex-1" />
              {cap.state === 'proposed' ? (
                <Button size="sm" onClick={() => void act(`${base}/capabilities/${cap.id}`, { action: 'keep' })}>
                  Keep
                </Button>
              ) : null}
              {cap.state !== 'written' ? (
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => void act(`${base}/capabilities/${cap.id}`, { action: 'drop' })}
                >
                  Drop
                </Button>
              ) : null}
            </div>
            {cap.description ? <p className="text-foreground">{cap.description}</p> : null}
            {cap.quote ? (
              <p className="text-xs text-muted-foreground">The texts say: &ldquo;{cap.quote}&rdquo;</p>
            ) : null}
            {cap.coverage?.record ? (
              <p className="text-xs text-muted-foreground">
                {cap.coverage.says} by <Record row={cap.coverage.record} />
                {cap.coverage.record.closed ? ', which is finished' : ', which is open'}
                {cap.coverage.quote ? `: “${cap.coverage.quote.text}”` : ''}
                {cap.coverage.reason ? ` ${cap.coverage.reason}` : ''}
              </p>
            ) : cap.coverage ? (
              <p className="text-xs text-muted-foreground">
                {cap.coverage.says}, says {cap.coverage.model ?? 'the first model'}. {cap.coverage.reason}
              </p>
            ) : null}
            {cap.coverage?.stands === 'differ' && cap.coverage.second ? (
              <p className="text-xs text-muted-foreground">
                {cap.coverage.second.says}, says {cap.coverage.second.model ?? 'the second model'}
                {cap.coverage.second.record ? (
                  <>
                    {' '}
                    (<Record row={cap.coverage.second.record} />)
                  </>
                ) : null}
                . {cap.coverage.second.reason}
              </p>
            ) : null}
            {cap.coverage?.stands === 'differ' && cap.coverage.second ? (
              <div className="flex flex-wrap gap-2" role="group" aria-label={`What covers ${cap.name}`}>
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => void act(`${base}/capabilities/${cap.id}`, { action: 'first' })}
                >
                  Take {cap.coverage.model ?? 'the first model'}&rsquo;s answer
                </Button>
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => void act(`${base}/capabilities/${cap.id}`, { action: 'second' })}
                >
                  Take {cap.coverage.second.model ?? 'the second model'}&rsquo;s answer
                </Button>
              </div>
            ) : null}
            {cap.coverage?.stands === 'settled' ? (
              <p className="text-xs text-muted-foreground">The two models differed: you took this answer.</p>
            ) : null}
            {cap.written ? (
              <p className="text-xs text-muted-foreground">
                Proposed in {cap.written.project} as a User Story: it waits there for that project&rsquo;s approval.
              </p>
            ) : null}
          </li>
        ))}
      </ul>
      {adding ? (
        <div className="grid max-w-xl gap-2">
          <Field>
            <FieldLabel>What the product gets from {data.service}</FieldLabel>
            <Input
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder="Scale idle functions to zero"
            />
          </Field>
          <Field>
            <FieldLabel>In a sentence</FieldLabel>
            <Textarea value={description} onChange={(event) => setDescription(event.target.value)} rows={2} />
          </Field>
          <div className="flex gap-2">
            <Button
              size="sm"
              disabled={!name.trim()}
              onClick={() =>
                void act(base + '/capabilities', { name, description }).then(() => {
                  setName('');
                  setDescription('');
                  setAdding(false);
                })
              }
            >
              Add to the list
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setAdding(false)}>
              Cancel
            </Button>
          </div>
        </div>
      ) : (
        <div>
          <Button size="sm" variant="ghost" onClick={() => setAdding(true)}>
            Add a capability of your own
          </Button>
        </div>
      )}

      <h4 className="font-medium text-foreground">The work every migration has</h4>
      <ul className="grid gap-1">
        {data.steps.map((step) => (
          <li key={step.step} className="grid gap-0.5 rounded-md border border-border p-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className={step.state === 'dropped' ? 'text-muted-foreground line-through' : 'text-foreground'}>
                {step.title}
              </span>
              <span className="text-xs text-muted-foreground">in {step.in}</span>
              {step.state === 'written' ? (
                <Badge tone="info" size="sm">
                  Proposed as a User Story
                </Badge>
              ) : null}
              <span className="flex-1" />
              {step.state === 'open' ? (
                <>
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => void act(`${base}/steps/${step.step}`, { action: 'write' })}
                  >
                    Propose it in {step.in}
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => void act(`${base}/steps/${step.step}`, { action: 'drop' })}
                  >
                    Not needed here
                  </Button>
                </>
              ) : null}
              {step.state === 'dropped' ? (
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => void act(`${base}/steps/${step.step}`, { action: 'reopen' })}
                >
                  Needed after all
                </Button>
              ) : null}
            </div>
            {step.state !== 'dropped' ? <p className="text-xs text-muted-foreground">{step.text}</p> : null}
          </li>
        ))}
      </ul>

      {data.others.length ? (
        <>
          <h4 className="font-medium text-foreground">Who else names {data.service}</h4>
          <ul className="grid gap-0.5">
            {data.others.map((other) => (
              <li key={other.project} className="text-foreground">
                {other.project}: {some(other.parts, 'part', 'parts')} of its documentation and{' '}
                {some(other.records, 'open record', 'open records')}. Each needs its own change.
              </li>
            ))}
          </ul>
        </>
      ) : null}

      {starting ? (
        <Confirm
          title={starting === 'listing' ? `List what ${data.service} does?` : 'Ask what covers each capability?'}
          about={
            starting === 'listing'
              ? `${data.listing.plan.answer?.model ?? 'A model'} reads the parts of the documentation and the titles of the records that name ${data.service}, and lists what the product gets from it. What it lists waits for you to keep or drop; what no text shows is left out. It is likely to cost ${
                  data.listing.plan.dollars === null
                    ? 'a sum its account does not say'
                    : 'about ' + dollars(data.listing.plan.dollars)
                }.`
              : `${data.covering.plan.answer?.model ?? 'A model'}${
                  data.covering.plan.judge ? ` and ${data.covering.plan.judge.model}` : ''
                } are each asked, without seeing the other, which record of ${data.by} covers each of ${some(data.covering.to_ask, 'capability', 'capabilities')}. The records of ${data.by} that lie closest are sent with each. It is likely to cost ${
                  data.covering.plan.dollars === null
                    ? 'a sum its account does not say'
                    : 'about ' + dollars(data.covering.plan.dollars)
                }. Nothing is written by it.`
          }
          action="Ask"
          run={() => postJson(base + '/runs', { which: starting })}
          onClose={() => setStarting(null)}
          onDone={() => plan.reload()}
        />
      ) : null}
      {proposing ? (
        <Confirm
          title={`Propose ${some(uncovered.length, 'User Story', 'User Stories')} in ${data.by}?`}
          about={`For each capability that two models found nothing to cover: ${uncovered
            .slice(0, 6)
            .map((cap) => cap.name)
            .join(
              '; ',
            )}${uncovered.length > 6 ? '; and more' : ''}. Each is proposed in ${data.by} once, with why it is needed, and waits there for that project's own approval. Nothing goes to GitHub by this.`}
          action="Propose them"
          run={() => postJson(base + '/propose', { capabilities: uncovered.map((cap) => cap.id) })}
          onClose={() => setProposing(false)}
          onDone={() => plan.reload()}
        />
      ) : null}
    </div>
  );
}
