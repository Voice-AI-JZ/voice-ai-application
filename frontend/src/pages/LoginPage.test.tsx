import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { AuthProvider } from "../auth/AuthContext";
import { LoginPage } from "./LoginPage";

function renderLogin() {
  return render(
    <MemoryRouter>
      <AuthProvider>
        <LoginPage role="admin" />
      </AuthProvider>
    </MemoryRouter>,
  );
}

describe("LoginPage", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.restoreAllMocks();
  });

  it("prefills the demo credentials when VITE_DEMO_PREFILL=true", () => {
    vi.stubEnv("VITE_DEMO_PREFILL", "true");
    vi.stubEnv("VITE_DEMO_ADMIN", "admin@guptagu.demo:Admin@12345");
    renderLogin();
    expect(screen.getByLabelText("Email")).toHaveValue("admin@guptagu.demo");
    expect(screen.getByLabelText("Password")).toHaveValue("Admin@12345");
  });

  it("leaves the fields empty when VITE_DEMO_PREFILL=false", () => {
    vi.stubEnv("VITE_DEMO_PREFILL", "false");
    vi.stubEnv("VITE_DEMO_ADMIN", "admin@guptagu.demo:Admin@12345");
    renderLogin();
    expect(screen.getByLabelText("Email")).toHaveValue("");
    expect(screen.getByLabelText("Password")).toHaveValue("");
  });

  it("shows the server message on 401", async () => {
    vi.stubEnv("VITE_DEMO_PREFILL", "false");
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ detail: "Invalid credentials" }), {
        status: 401,
        headers: { "content-type": "application/json" },
      }),
    );
    renderLogin();
    await userEvent.type(screen.getByLabelText("Email"), "admin@guptagu.demo");
    await userEvent.type(screen.getByLabelText("Password"), "wrong");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Invalid credentials"));
  });
});
