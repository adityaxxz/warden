import { AddressSchema, ProfileSchema } from "./profile";

/** Profile edits saved as drafts: every field optional, nested ones too. */
export const ProfileDraftSchema = ProfileSchema.extend({ address: AddressSchema.partial() }).partial();

export function parseDraft(input: unknown) {
  return ProfileDraftSchema.parse(input);
}
