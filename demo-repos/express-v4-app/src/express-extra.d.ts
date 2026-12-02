// Methods that Express provides at runtime but the type package does not declare.
import "express-serve-static-core";

declare module "express-serve-static-core" {
  interface Application {
    del: IRouterMatcher<this>;
  }
  interface Request {
    acceptsLanguage(...langs: string[]): string | false;
    acceptsCharset(...charsets: string[]): string | false;
  }
}
