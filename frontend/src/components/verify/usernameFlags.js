/**
 * Maps every username-quality flag the backend can return
 * (backend/validators/score_calculator.py -> analyze_username_quality)
 * into a human-friendly title, icon, and explanation.
 *
 * This list mirrors ALL flags the backend currently supports — not just
 * a couple of examples. If the backend adds a new flag later, add one
 * entry here and it will automatically show up (see UNKNOWN_FLAG_FALLBACK
 * for flags this file doesn't yet know about, so nothing silently
 * disappears).
 */
import {
  Hash,
  Repeat,
  Keyboard,
  Type,
  Waves,
  AlignJustify,
  Sparkles,
  HelpCircle,
} from 'lucide-react';

export const FLAG_DEFINITIONS = {
  all_digits: {
    title: 'All Numbers',
    icon: Hash,
    description:
      'The username is made up entirely of digits, which is unusual for a personal mailbox and often seen in auto-generated accounts.',
  },
  char_repetition: {
    title: 'Repeated Characters',
    icon: Repeat,
    description:
      'The same character repeats several times in a row — a pattern common in randomly generated usernames.',
  },
  keyboard_walk: {
    title: 'Keyboard Pattern',
    icon: Keyboard,
    description:
      'The username appears to follow adjacent keyboard keys, which is common in randomly generated usernames.',
  },
  no_vowels: {
    title: 'No Vowels',
    icon: Type,
    description:
      'The username contains no vowels, making it look less like a natural word or name.',
  },
  low_vowel_ratio: {
    title: 'Low Vowel Ratio',
    icon: Type,
    description:
      'The username has very few vowels relative to its length, which is uncommon in real names or words.',
  },
  grouped_vowels: {
    title: 'Vowel Cluster',
    icon: Waves,
    description:
      'Several vowels appear together in a row — a pattern rarely seen in natural names.',
  },
  consonant_cluster: {
    title: 'Excessive Consonants',
    icon: AlignJustify,
    description:
      'The username contains an unusually long run of consonants, which may indicate an auto-generated username.',
  },
  high_entropy: {
    title: 'High Randomness',
    icon: Sparkles,
    description:
      'The character pattern in this username looks highly random rather than a recognizable word or name.',
  },
};

// Used only if the backend ever returns a flag this file doesn't know
// about yet — keeps it visible (raw name) instead of silently dropping it.
const UNKNOWN_FLAG_FALLBACK = (flagName) => ({
  title: flagName.replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase()),
  icon: HelpCircle,
  description: 'This username pattern was flagged by our analysis.',
});

export function getFlagInfo(flagName) {
  return FLAG_DEFINITIONS[flagName] || UNKNOWN_FLAG_FALLBACK(flagName);
}
