import { Routes } from '@angular/router';
import { loggedIn } from './session';

export const routes: Routes = [
  { path: 'login', loadComponent: () => import('./pages/login').then((m) => m.LoginPage) },
  { path: '', canActivate: [loggedIn], loadComponent: () => import('./pages/home').then((m) => m.HomePage) },
  // Printed QR labels and saved links point at these two, so the paths must never change.
  { path: 'location/:code', canActivate: [loggedIn], loadComponent: () => import('./pages/location').then((m) => m.LocationPage) },
  { path: 'box/:code', canActivate: [loggedIn], loadComponent: () => import('./pages/box').then((m) => m.BoxPage) },
  { path: 'locations', canActivate: [loggedIn], loadComponent: () => import('./pages/locations').then((m) => m.LocationsPage) },
  { path: 'labels', canActivate: [loggedIn], loadComponent: () => import('./pages/labels').then((m) => m.LabelsPage) },
  { path: '**', redirectTo: '' },
];
