import { ApplicationConfig, provideBrowserGlobalErrorListeners } from '@angular/core';
import { provideHttpClient } from '@angular/common/http';
import { provideRouter, withComponentInputBinding } from '@angular/router';
import { routes } from './app.routes';

export const appConfig: ApplicationConfig = {
  providers: [
    provideBrowserGlobalErrorListeners(),
    // HttpClient echoes Django's XSRF-TOKEN cookie back as a header on its own.
    provideHttpClient(),
    provideRouter(routes, withComponentInputBinding()),
  ],
};
