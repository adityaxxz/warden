import { ProfileSchema } from "./profile";

/** Profile edits saved as drafts: every field optional, nested ones too. */
export const ProfileDraftSchema = ProfileSchema.deepPartial();

export function parseDraft(input: unknown) {
  return ProfileDraftSchema.parse(input);
}
