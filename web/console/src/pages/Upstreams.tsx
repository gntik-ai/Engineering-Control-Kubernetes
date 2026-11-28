import { Alert, Badge, Button } from '@gntik-ai/ui';
import { useState } from 'react';
import { apiUrl } from '../api';

interface Upstream {
  /** The name a task asks for it by. */
  id: string;
  name: string;
  /** It takes a shape and keeps the model to it, by what OpenRouter lists. */
  holds_shape: boolean;
  reasons: boolean;
  max_output: number | null;
  /** US dollars a million tokens. */
  input: number | null;
  output: number | null;
  quantization: string | null;
  uptime: number | null;
}

const price = (value: number | null) => (value === null ? 'no price' : '$' + value.toFixed(value < 1 ? 3 : 2));

/**
 * The upstream providers OpenRouter serves a model through, read when asked for: what a
 * task names each by, whether it holds the model to the shape of an answer, how long an
 * answer it lets the model write, and what it charges. One or more can be put into the
 * setting from here.
 */
export function Upstreams({
  model,
  value,
  onChange,
}: {
  model: string;
  value: string;
  onChange: (value: string) => void;
}) {
  const [found, setFound] = useState<{ model: string; upstreams: Upstream[] } | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const chosen = value
    .split(',')
    .map((entry) => entry.trim())
    .filter(Boolean);
  const read = async () => {
    setBusy(true);
    setProblem(null);
    try {
      const response = await fetch(apiUrl('models/upstreams', { model }), {
        credentials: 'same-origin',
        headers: { Accept: 'application/json' },
      });
      const body = (await response.json().catch(() => ({}))) as { detail?: string; upstreams?: Upstream[] };
      if (!response.ok) throw new Error(body.detail ?? `The list could not be read (${response.status}).`);
      setFound({ model, upstreams: body.upstreams ?? [] });
    } catch (error) {
      setProblem(error instanceof Error ? error.message : 'The list could not be read.');
    } finally {
      setBusy(false);
    }
  };
  const toggle = (id: string) =>
    onChange((chosen.includes(id) ? chosen.filter((entry) => entry !== id) : [...chosen, id]).join(','));
  if (!model) return null;
  const shown = found && found.model === model ? found.upstreams : null;
  return (
    <div className="grid max-w-2xl gap-2 text-sm">
      <div>
        <Button type="button" size="sm" variant="secondary" loading={busy} onClick={() => void read()}>
          {shown ? 'Read the upstreams again' : `Show the upstreams of ${model}`}
        </Button>
      </div>
      {problem ? <Alert tone="destructive" title={problem} onDismiss={() => setProblem(null)} /> : null}
      {shown && !shown.length ? <p className="text-foreground">OpenRouter lists no upstream for this model.</p> : null}
      {shown && shown.length ? (
        <>
          <p className="text-[12px] text-muted-foreground">
            As OpenRouter lists them now, the cheapest first. Prices are US dollars a million tokens, read and written.
            Choose the ones the task may be asked through; with none chosen, OpenRouter chooses.
          </p>
          <ul className="grid gap-1">
            {shown.map((entry) => (
              <li key={entry.id} className="flex flex-wrap items-center gap-2 rounded-md border border-border p-2">
                <Button
                  type="button"
                  size="sm"
                  variant={chosen.includes(entry.id) ? 'primary' : 'secondary'}
                  aria-pressed={chosen.includes(entry.id)}
                  onClick={() => toggle(entry.id)}
                >
                  {chosen.includes(entry.id) ? 'Chosen' : 'Choose'}
                </Button>
                <span className="font-mono text-[13px] text-foreground">{entry.id}</span>
                {entry.name.toLowerCase() !== entry.id.toLowerCase() ? (
                  <span className="text-muted-foreground">{entry.name}</span>
                ) : null}
                <Badge tone={entry.holds_shape ? 'success' : 'warning'} size="sm">
                  {entry.holds_shape ? 'Holds the model to a shape' : 'Does not hold it to a shape'}
                </Badge>
                <span className="text-[12px] text-muted-foreground">
                  {price(entry.input)} / {price(entry.output)}
                  {entry.max_output ? ` · answers up to ${entry.max_output.toLocaleString('en')} tokens` : ''}
                  {entry.quantization && entry.quantization !== 'unknown' ? ` · ${entry.quantization}` : ''}
                  {entry.uptime !== null ? ` · answered ${entry.uptime}% of the last half hour` : ''}
                </span>
              </li>
            ))}
          </ul>
        </>
      ) : null}
    </div>
  );
}
