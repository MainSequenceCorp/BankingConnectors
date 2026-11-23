import { connectorViteConfig } from "@dev-mainsequence/erp-connector-base/vite";
import { defineConfig } from "vite";

export default defineConfig(({ command }) => connectorViteConfig(command, 38793, 38796));
