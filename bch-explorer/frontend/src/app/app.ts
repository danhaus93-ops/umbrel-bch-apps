import { Location } from '@angular/common';
import {
  Component,
  HostListener,
  OnInit,
  Inject,
  LOCALE_ID,
  HostBinding,
} from '@angular/core';
import { Router, NavigationEnd } from '@angular/router';
import { StateService } from '@app/services/state.service';
import { NgbTooltipConfig } from '@ng-bootstrap/ng-bootstrap';
import { SeoService } from '@app/services/seo.service';
import { ThemeService } from '@app/services/theme.service';

@Component({
  selector: 'app-root',
  templateUrl: './app.html',
  styleUrls: ['./app.scss'],
  standalone: false,
  providers: [NgbTooltipConfig],
})
export class App implements OnInit {
  constructor(
    public router: Router,
    private stateService: StateService,
    private seoService: SeoService,
    private location: Location,
    tooltipConfig: NgbTooltipConfig,
    // The theme service puts the LoneStrike look on when it starts. With no theme
    // selector in our footer, only pages that draw blocks or fees started it: an
    // address opened from a link stayed dark blue.
    readonly themeService: ThemeService,
    @Inject(LOCALE_ID) private locale: string
  ) {
    if (
      this.locale.startsWith('ar') ||
      this.locale.startsWith('fa') ||
      this.locale.startsWith('he')
    ) {
      this.dir = 'rtl';
      this.class = 'rtl-layout';
    } else {
      this.class = 'ltr-layout';
    }

    tooltipConfig.animation = false;
    tooltipConfig.container = 'body';
    tooltipConfig.triggers = 'hover';
  }

  @HostBinding('attr.dir') dir = 'ltr';
  @HostBinding('class') class;

  @HostListener('document:keydown', ['$event'])
  handleKeyboardEvents(event: KeyboardEvent) {
    if (
      event.target instanceof HTMLInputElement ||
      event.target instanceof HTMLTextAreaElement
    ) {
      return;
    }
    // prevent arrow key horizontal scrolling
    if (['ArrowLeft', 'ArrowRight'].indexOf(event.code) > -1) {
      event.preventDefault();
    }
    this.stateService.keyNavigation$.next(event);
  }

  ngOnInit() {
    this.router.events.subscribe((val) => {
      if (val instanceof NavigationEnd) {
        this.seoService.updateCanonical(this.location.path());
      }
    });
  }
}
