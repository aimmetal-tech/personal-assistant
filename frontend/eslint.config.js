import eslint from "@eslint/js"
import ts from "typescript-eslint"
export default ts.config(eslint.configs.recommended,...ts.configs.recommended)
