// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 William Johnason / axoviq.com
import type { Components } from "react-markdown";
import { SafeImage, SafeLink } from "./SafeMarkdownParts";

// The `components` every <ReactMarkdown> in the app uses, next to markdownPlugins.
// A test fails if a renderer is added without it.
export const markdownComponents: Components = { a: SafeLink, img: SafeImage };
