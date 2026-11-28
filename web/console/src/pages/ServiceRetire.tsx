import { Alert, Badge, Button } from '@gntik-ai/ui';
import { useState } from 'react';
import { ApiError, apiUrl, postJson, useResource } from '../api';
import { Confirm } from '../confirm';
import { LoadError, When } from '../parts';
import { some, whole } from './ChoiceRun';

interface Retirement {
  service: string;
  by: string;
  stage: string;
  retired: boolean;
  /** Whether a batch was carried out for it that could be taken back. */
  carried_out: boolean;
  searched_at: string | null;
  repository: string | null;
  words: string[];
  error: string | null;
  more: boolean;
  stale: boolean;
  found: number;
  accepted: number;
  left: number;
  places: { path: string; words: string[]; accepted: boolean; folder: string }[];
  proposed: string[];
  can_retire: boolean;
  why_not: string | null;
}

const said = (error: unknown) =>
  error instanceof ApiError ? error.message : 'The change could not be made. Try again.';

/**
 * Cut-over and retirement: the search of the repository that shows whether anything still
 * names the service, what of it is accepted, the removals as Issues, and retiring it. And
 * taking the whole replacement back.
 */
export function Retiring({ project, id, onChanged }: { project: string; id: string; onChanged: () => void }) {
  const base = `projects/${encodeURIComponent(project)}/replacements/${id}`;
  const found = useResource<Retirement>(apiUrl(base + '/retirement'), 60000, { keepPreviousData: true });
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [retiring, setRetiring] = useState(false);
  const [taking, setTaking] = useState(false);
  const data = found.data;
  if (!data) return <LoadError resource={found} />;
  const act = (action: string, paths?: string[]) => {
    setBusy(action + (paths?.[0] ?? ''));
    setProblem(null);
    postJson(base + '/retirement', { action, paths: paths ?? [] })
      .then(() => found.reload())
      .catch((error: unknown) => setProblem(said(error)))
      .finally(() => setBusy(null));
  };
  const past = data.stage === 'cut_over' || data.stage === 'retired';
  const left = data.places.filter((place) => !place.accepted);
  const toPropose = new Set(left.map((place) => place.folder).filter((folder) => !data.proposed.includes(folder)));
  return (
    <div className="grid gap-2 rounded-lg border border-border p-3">
      <h3 className="font-medium text-foreground">Cut-over and retirement</h3>
      <p className="text-xs text-muted-foreground">
        {data.service} is retired when a search of the repository for every word that names it finds nothing, or when
        you accepted each place it still finds. The search is GitHub&rsquo;s, over the default branch; no model is
        asked. Retired, the service leaves the project&rsquo;s list, and its open bugs are proposed for closing.
      </p>
      <LoadError resource={found} />
      {problem ? <Alert tone="destructive" title={problem} onDismiss={() => setProblem(null)} /> : null}
      {data.retired ? (
        <p className="text-foreground">{data.service} is retired.</p>
      ) : (
        <>
          <p className="text-foreground">
            {data.searched_at ? (
              <>
                Searched <When value={data.searched_at} /> for {data.words.map((word) => `“${word}”`).join(', ')}:{' '}
                {some(data.found, 'file names', 'files name')} it, {whole(data.accepted)} accepted as{' '}
                {data.accepted === 1 ? 'it is' : 'they are'}, {whole(data.left)} left.
                {data.more ? ' There are more than the search could read.' : ''}
              </>
            ) : (
              'The repository was not searched yet.'
            )}
          </p>
          {data.why_not && past ? <Alert tone="info" title={data.why_not} /> : null}
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="secondary" loading={busy === 'search'} onClick={() => act('search')}>
              Search the repository
            </Button>
            {toPropose.size ? (
              <Button size="sm" variant="secondary" loading={busy === 'propose'} onClick={() => act('propose')}>
                Propose the removal in {some(toPropose.size, 'folder', 'folders')} as Issues
              </Button>
            ) : null}
            <Button size="sm" disabled={!data.can_retire} onClick={() => setRetiring(true)}>
              Retire {data.service}
            </Button>
          </div>
          {data.places.length ? (
            <ul className="grid gap-0.5">
              {data.places.map((place) => (
                <li key={place.path} className="flex flex-wrap items-center gap-2">
                  <span className="font-mono text-xs text-foreground">{place.path}</span>
                  <span className="text-xs text-muted-foreground">{place.words.join(', ')}</span>
                  {data.proposed.includes(place.folder) && !place.accepted ? (
                    <Badge tone="info" size="sm">
                      Its removal is proposed
                    </Badge>
                  ) : null}
                  <span className="flex-1" />
                  <Button
                    size="sm"
                    variant={place.accepted ? 'primary' : 'ghost'}
                    aria-pressed={place.accepted}
                    loading={busy === (place.accepted ? 'unaccept' : 'accept') + place.path}
                    onClick={() => act(place.accepted ? 'unaccept' : 'accept', [place.path])}
                  >
                    {place.accepted ? 'Accepted as it is' : 'Accept as it is'}
                  </Button>
                </li>
              ))}
            </ul>
          ) : null}
        </>
      )}
      {!data.retired ? (
        <div>
          <Button size="sm" variant="ghost" onClick={() => setTaking(true)}>
            Take the replacement back
          </Button>
        </div>
      ) : null}
      {retiring ? (
        <Confirm
          title={`Retire ${data.service}?`}
          about={`The search found ${some(data.found, 'file', 'files')} that still ${data.found === 1 ? 'names' : 'name'} it, and you accepted ${data.found === 1 ? 'it' : 'each'} as ${data.found === 1 ? 'it is' : 'they are'}. ${data.service} leaves the project's list. Work on it stays held, and its open bugs are proposed for closing as not going to be fixed.`}
          action="Retire it"
          run={() => postJson(base + '/retirement', { action: 'retire' })}
          onClose={() => setRetiring(false)}
          onDone={() => {
            found.reload();
            onChanged();
          }}
        />
      ) : null}
      {taking ? (
        <Confirm
          title={`Take back that ${data.by} replaces ${data.service}?`}
          about={`${
            data.carried_out
              ? 'Every batch that was carried out for it is taken back, the newest first: what was closed is opened again, on GitHub too; labels come off; texts are put back as they were. '
              : ''
          }What was said of each record comes off, nothing is held any more, and the statement is withdrawn. What was proposed in ${data.by} stays there. What cannot be put back is listed.`}
          action="Take it back"
          run={() => postJson(base + '/take-back')}
          onClose={() => setTaking(false)}
          onDone={onChanged}
        />
      ) : null}
    </div>
  );
}
