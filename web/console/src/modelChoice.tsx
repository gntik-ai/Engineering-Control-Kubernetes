import { Input, SimpleSelect } from '@gntik-ai/ui';
import { useState } from 'react';
import type { ModelChoices, WorkedWith } from './api';

/** Choosing the model the supervisor works with on one provider, and how hard it reasons. */

export const PROVIDER_NAMES: Record<string, string> = { claude: 'Claude', chatgpt: 'ChatGPT' };
const LEVELS: Record<string, string> = {
  low: 'Low',
  medium: 'Medium',
  high: 'High',
  xhigh: 'Extra high',
  max: 'Maximum',
  ultra: 'Ultra',
};
const DEFAULT = '__default__';
const OTHER = '__other__';

export interface Chosen {
  model: string | null;
  effort: string | null;
}

/** "GPT-6.1-Sol, low reasoning": a model by its title where the platform lists it. */
export function modelAs(choices: ModelChoices | undefined, model: string, effort?: string | null): string {
  const known = choices?.models.find((item) => item.name === model);
  return [known?.title ?? model, effort ? `${(LEVELS[effort] ?? effort).toLowerCase()} reasoning` : null]
    .filter(Boolean)
    .join(', ');
}

/** How it is known which model an agent worked with, in a sentence. */
export function knownAs(worked: WorkedWith): string {
  if (worked.known === 'said') return 'The client named this model in its own record of the step.';
  if (worked.known === 'named') return 'The flow named this model for the step; this client does not say which it took.';
  if (worked.known === 'default')
    return 'The step named no model, so the platform named this one: the latest of the family that makers and checkers work with.';
  return 'The step named no model and this client does not say which it took: this is what the client in the sandbox takes by itself.';
}

/** What a client takes when nothing is chosen, where that is known: "GPT-6.1-Sol, low reasoning". */
function ownAs(choices: ModelChoices | undefined): string {
  const own = choices?.own;
  if (!own) return '';
  return modelAs(choices, own.model, own.effort);
}

/** "Opus, high reasoning", or what stands for nothing chosen. */
export function chosenAs(choices: ModelChoices | undefined, { model, effort }: Chosen): string {
  const parts = [
    model ? modelAs(choices, model) : null,
    effort ? `${(LEVELS[effort] ?? effort).toLowerCase()} reasoning` : null,
  ];
  const own = ownAs(choices);
  return parts.filter(Boolean).join(', ') || `the client’s own choice${own ? ` (${own})` : ''}`;
}

export function ModelChoice({
  provider,
  choices,
  value,
  onChange,
  disabled = false,
  allowOther = true,
  forFlow = false,
}: {
  provider: string;
  choices: ModelChoices | undefined;
  value: Chosen;
  onChange: (next: Chosen) => void;
  disabled?: boolean;
  /** Whether a name the platform does not list can be written. */
  allowOther?: boolean;
  /** For a flow's task: where nothing is chosen the platform names the model, not the client. */
  forFlow?: boolean;
}) {
  const models = choices?.models ?? [];
  const known = models.find((item) => item.name === value.model);
  const [writing, setWriting] = useState(false);
  const levels = known?.efforts ?? choices?.efforts ?? [];
  const name = PROVIDER_NAMES[provider] ?? provider;
  const own = ownAs(choices);
  const nothing =
    forFlow && choices?.flow
      ? `The platform’s choice (${modelAs(choices, choices.flow)}, the latest)`
      : `The client’s own choice${own ? ` (${own})` : ''}`;
  // A level the newly chosen model does not have is not carried over to it.
  const withModel = (model: string | null) => {
    const next = models.find((item) => item.name === model);
    const kept = value.effort && (next?.efforts ?? choices?.efforts ?? []).includes(value.effort);
    onChange({ model, effort: kept ? value.effort : null });
  };
  return (
    <div className="flex flex-wrap items-start gap-2">
      <SimpleSelect
        aria-label={`Model on ${name}`}
        className="w-80"
        disabled={disabled}
        items={[
          { value: DEFAULT, label: nothing },
          ...models.map((item) => ({ value: item.name, label: item.title })),
          ...(value.model && !known ? [{ value: value.model, label: value.model }] : []),
          ...(allowOther ? [{ value: OTHER, label: 'Another name…' }] : []),
        ]}
        value={writing ? OTHER : (value.model ?? DEFAULT)}
        onValueChange={(next) => {
          if (next === OTHER) {
            setWriting(true);
            return;
          }
          setWriting(false);
          withModel(!next || next === DEFAULT ? null : next);
        }}
      />
      {writing ? (
        <Input
          aria-label={`The model’s name on ${name}`}
          className="w-56"
          maxLength={60}
          placeholder="As the client takes it"
          disabled={disabled}
          value={value.model ?? ''}
          onValueChange={(text) => onChange({ model: text.trim() || null, effort: value.effort })}
        />
      ) : null}
      <SimpleSelect
        aria-label={`Reasoning on ${name}`}
        className="w-44"
        disabled={disabled}
        items={[
          { value: DEFAULT, label: 'The model’s own level' },
          ...levels.map((level) => ({ value: level, label: `${LEVELS[level] ?? level} reasoning` })),
        ]}
        value={value.effort ?? DEFAULT}
        onValueChange={(next) => onChange({ model: value.model, effort: !next || next === DEFAULT ? null : next })}
      />
    </div>
  );
}
