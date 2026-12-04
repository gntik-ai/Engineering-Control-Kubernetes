import { Alert, Badge, Button, Card, CardBody, CardHeader, CardTitle, Skeleton, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@gntik-ai/ui';
import { useState } from 'react';
import { apiUrl, postJson, useResource } from '../api';
import { Confirm } from '../confirm';
import { LoadError, TableFrame, When, mono } from '../parts';
import { some, whole } from './ChoiceRun';

interface Counted {
  bugs: number;
  in_ten: number;
  in_five: number;
  first: number;
  mrr: number;
  not_found: number;
}
interface Shown {
  fixes: { closed: number; found: number; none: number; failed: number; left: number };
  can_measure: boolean;
  methods: Record<string, string>;
  run: { id: string; state: string; detail: string | null; started_at: string; being_measured: boolean } | null;
  measurement: {
    state: 'done' | 'failed';
    detail: string | null;
    measured_at: string;
    summary: {
      methods: Record<string, Counted>;
      best: string;
      bugs: number;
      fix_gone: number;
      /** Absent in a measurement made before these were told apart. */
      tests_only?: number;
      no_code?: number;
      given: number;
      candidates: number;
      code_files: number;
      with_summaries: number;
    } | null;
    cases: { number: number | null; title: string; fix: string[]; places: Record<string, number | null> }[];
  } | null;
}

const share = (part: number, of: number) => (of ? `${Math.round((100 * part) / of)}%` : '');
const ORDER = ['words', 'meaning', 'pairs'];

/**
 * Where a bug is looked for: how the closed bugs were fixed, read from GitHub, and how
 * often the ranking of likely files puts a file of the fix among the ten an agent is given.
 */
export function BugSuspects({ project }: { project: string }) {
  const base = 'projects/' + encodeURIComponent(project) + '/bugs/suspects';
  const [asking, setAsking] = useState(false);
  const peek = useResource<Shown>(apiUrl(base), 60_000, { keepPreviousData: true });
  const busy = peek.data?.run ? ['queued', 'running', 'waiting'].includes(peek.data.run.state) || peek.data.run.being_measured : false;
  const live = useResource<Shown>(apiUrl(base), busy ? 5000 : 600_000, { keepPreviousData: true });
  const data = (busy ? live.data : null) ?? peek.data;
  if (!data) return peek.error ? <LoadError resource={peek} /> : <Skeleton className="h-24 w-full" />;
  const { fixes, measurement, run } = data;
  const summary = measurement?.summary ?? null;
  const methods = summary ? ORDER.filter((key) => summary.methods[key]) : [];
  return (
    <Card id="bug-suspects" className="scroll-mt-20">
      <CardHeader>
        <CardTitle>Where a bug is looked for</CardTitle>
      </CardHeader>
      <CardBody className="grid gap-3 text-sm">
        <p className="text-[13px] text-muted-foreground">
          Before an agent fixes a bug, the platform can rank the files of the code by how likely the bug is in them,
          and say how bugs like it were fixed before. Neither asks a model: the map of the code, the ranking service
          and GitHub’s record of each closed issue are read. How a closed bug was fixed is read by itself, a few at a
          time.
        </p>
        <p>
          {fixes.closed === 0
            ? 'This project has no closed bug yet.'
            : `Of ${some(fixes.closed, 'closed bug', 'closed bugs')}, the fix of ${whole(fixes.found)} is known` +
              (fixes.none ? `; GitHub’s record of ${whole(fixes.none)} names no commit and no merged pull request` : '') +
              (fixes.failed ? `; ${some(fixes.failed, 'could not be read and is tried again', 'could not be read and are tried again')}` : '') +
              (fixes.left ? `; ${some(fixes.left, 'is not read yet', 'are not read yet')}` : '') +
              '.'}
        </p>
        {run && busy ? (
          <Alert
            tone="info"
            title={
              run.being_measured
                ? 'The map was asked about the past bugs. The ranking is being measured.'
                : 'A run is asking the map of the code about the past bugs.'
            }
            description={run.detail ?? undefined}
          />
        ) : null}
        {run && run.state === 'failed' && (!measurement || measurement.state === 'failed') ? (
          <Alert tone="warning" title="The last measurement did not get through." description={measurement?.detail ?? run.detail ?? undefined} />
        ) : null}
        {summary && measurement ? (
          <div className="grid gap-2">
            <p>
              Measured <When value={measurement.measured_at} /> on {some(summary.bugs, 'closed bug', 'closed bugs')} whose
              fix is known: how often a file the fix changed is among the {summary.given} an agent would be given, of{' '}
              {whole(summary.code_files)} files of code.
              {summary.fix_gone
                ? ` ${some(summary.fix_gone, 'bug was', 'bugs were')} left out: the code the fix changed is no longer where it was, moved or removed since.`
                : ''}
              {summary.tests_only
                ? ` ${some(summary.tests_only, 'bug was', 'bugs were')} left out: the fix changed tests only, and a bug does not lie in the test its fix added.`
                : ''}
              {summary.no_code
                ? ` ${some(summary.no_code, 'bug was', 'bugs were')} left out: the fix changed no code, only settings or texts.`
                : ''}
            </p>
            <TableFrame>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Ranked by</TableHead>
                    <TableHead className="text-right">Among the {summary.given}</TableHead>
                    <TableHead className="text-right">Among five</TableHead>
                    <TableHead className="text-right">First</TableHead>
                    <TableHead className="text-right">Not found at all</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {methods.map((key) => {
                    const counted = summary.methods[key]!;
                    return (
                      <TableRow key={key}>
                        <TableCell>
                          {data.methods[key] ?? key}
                          {key === summary.best ? (
                            <Badge tone="info" size="sm" className="ms-2">
                              What an agent is given
                            </Badge>
                          ) : null}
                        </TableCell>
                        <TableCell className={mono + ' text-right'}>
                          {share(counted.in_ten, counted.bugs)} ({whole(counted.in_ten)})
                        </TableCell>
                        <TableCell className={mono + ' text-right'}>{share(counted.in_five, counted.bugs)}</TableCell>
                        <TableCell className={mono + ' text-right'}>{share(counted.first, counted.bugs)}</TableCell>
                        <TableCell className={mono + ' text-right'}>{whole(counted.not_found)}</TableCell>
                      </TableRow>
                    );
                  })}
                </TableBody>
              </Table>
            </TableFrame>
            <p className="text-[12px] text-muted-foreground">
              The code is read as it stands now, with the fixes in it, so a name a fix added can be found by the words
              of its own bug; and a report that names the file is easy for every way. It compares the ways of ranking
              with one another, not how hard the bugs were. A run gives its agent the files in the order that stood
              best here (where the first file of a fix stood highest on average); a project that has measured nothing
              is given the map’s own order.
              {summary.with_summaries ? '' : ' The project has no summaries of its code: the files are read by their path and what they define.'}
            </p>
            {measurement.cases.length ? (
              <details className="text-[13px]">
                <summary>The bugs whose fix stood worst</summary>
                <ul className="mt-2 grid gap-1.5">
                  {measurement.cases.slice(0, 15).map((bug) => (
                    <li key={bug.number ?? bug.title}>
                      <span className="text-foreground">
                        #{bug.number} {bug.title}
                      </span>
                      <span className="text-muted-foreground">
                        {' '}
                        · fixed in <span className="font-mono text-[12px]">{bug.fix.join(', ')}</span> ·{' '}
                        {bug.places[summary.best] === null || bug.places[summary.best] === undefined
                          ? 'not among what the map found'
                          : `place ${bug.places[summary.best]}`}
                      </span>
                    </li>
                  ))}
                </ul>
              </details>
            ) : null}
          </div>
        ) : measurement?.state === 'failed' && !busy ? null : !busy ? (
          <p className="text-muted-foreground">The ranking was not measured on this project’s past fixes yet.</p>
        ) : null}
        <div>
          <Button variant="secondary" disabled={busy || !data.can_measure || fixes.found === 0} onClick={() => setAsking(true)}>
            Measure on past fixes
          </Button>
          {fixes.found === 0 && fixes.closed > 0 ? (
            <span className="ms-2 text-[12px] text-muted-foreground">Once the fix of a closed bug is known.</span>
          ) : null}
        </div>
        {asking ? (
          <Confirm
            title="Measure the ranking on past fixes?"
            about={`A run clones the repository and asks the map of its code about ${some(fixes.found, 'closed bug', 'closed bugs')} whose fix is known. It uses one sandbox, for up to an hour on a large repository. No agent works in it, no model is asked and nothing is changed anywhere.`}
            action="Measure"
            run={() => postJson(base + '/measure')}
            onClose={() => setAsking(false)}
            onDone={() => {
              peek.reload();
              live.reload();
            }}
          />
        ) : null}
      </CardBody>
    </Card>
  );
}
