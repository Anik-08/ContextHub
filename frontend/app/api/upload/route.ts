import { put } from "@vercel/blob";
import { jwtVerify } from "jose";
import { NextResponse } from "next/server";

const encoder = new TextEncoder();
const ALLOWED_CONTENT_TYPES = new Set(["application/pdf", "application/zip"]);

function bearerToken(request: Request): string | null {
  const auth = request.headers.get("authorization");
  if (!auth?.startsWith("Bearer ")) return null;
  return auth.slice("Bearer ".length);
}

export async function POST(request: Request): Promise<NextResponse> {
  const token = bearerToken(request);
  const secret = process.env.SECRET_KEY;
  if (!token) {
    return NextResponse.json({ error: "Not authenticated" }, { status: 401 });
  }
  if (!secret) {
    return NextResponse.json(
      { error: "Upload auth not configured (missing SECRET_KEY)" },
      { status: 500 },
    );
  }
  try {
    await jwtVerify(token, encoder.encode(secret), { algorithms: ["HS256"] });
  } catch {
    return NextResponse.json({ error: "Not authenticated" }, { status: 401 });
  }

  let form: FormData;
  try {
    form = await request.formData();
  } catch {
    return NextResponse.json({ error: "Invalid form data" }, { status: 400 });
  }

  const file = form.get("file");
  if (!(file instanceof File)) {
    return NextResponse.json({ error: "Missing file" }, { status: 400 });
  }
  if (!ALLOWED_CONTENT_TYPES.has(file.type)) {
    return NextResponse.json(
      { error: "Only PDF and ZIP files are supported." },
      { status: 415 },
    );
  }

  try {
    const blob = await put(file.name, file, {
      access: "public",
      addRandomSuffix: true,
    });
    return NextResponse.json({ url: blob.url });
  } catch (error) {
    return NextResponse.json(
      { error: (error as Error).message },
      { status: 500 },
    );
  }
}
