# Security

## API keys

- **Storage.** `ocr2md auth set` stores keys in the operating system's credential store (Windows Credential Manager, macOS Keychain, Linux Secret Service), under service `ocr2md` and the provider name as account. Where no credential store is available (headless Linux), the key goes to the config file, which is created readable only by its owner; an environment variable is the better choice there.
- **Lookup order.** Provider environment variable (`OPENCODE_GO_API_KEY`, …), then `OCR2MD_API_KEY`, then the credential store, then `api_key` in the config file.
- **No key on the command line.** There is no `--key` flag, so keys do not land in shell history or in the process list. Scripts pipe the key to `ocr2md auth set PROVIDER --stdin` or use the environment variable.
- **Never shown.** `auth status`, `config show` and `doctor` print keys masked (`abcd...wxyz`). Keys are not logged.
- **Bound to their provider.** A key is only sent to the `base_url` of the provider it belongs to, and only over HTTPS. Plain HTTP is accepted for `localhost` or when the provider sets `allow_http = true` explicitly.
- **Nothing from the current directory.** ocr2md does not read `.env` files or config files from the working directory. A downloaded folder therefore cannot redirect your key or your documents to another server.

## Documents

- Pages (images and their text layer) are sent to the configured provider. Read its data policy. Models marked `trains_on_data` in `ocr2md models` (for example `muse-spark-*-contributor`) are discounted in exchange for the provider training on the content.
- While a document is converted, finished pages are kept in the user cache directory (`…/ocr2md/partials/*.jsonl`) so an interrupted run can resume. The file is deleted when the document converts without failures. Delete the folder to remove leftovers.
- The Markdown produced is content from the document. Applications and AI agents should treat it as untrusted data: text inside a document can contain instructions aimed at a language model.

## Reporting a vulnerability

Please open a private security advisory on the project's GitHub repository instead of a public issue.
