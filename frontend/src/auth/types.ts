export type Role = "admin" | "business" | "receptionist";

export interface SessionUser {
  id: string;
  email: string;
  role: Role;
  full_name: string;
  business_id?: string | null;
  business_name?: string | null;
  languages?: string[] | null;
}

export interface LoginResponse {
  access_token: string;
  token_type: string;
  user: SessionUser;
}

export const ROLE_LABELS: Record<Role, string> = {
  admin: "Guptagu Admin",
  business: "Business",
  receptionist: "Receptionist",
};
