/**
 * Schedule Management System
 * Handles CRUD operations for schedules, members, and overrides
 */

class ScheduleManager {
    constructor() {
        this.baseUrl = '/vfmDigitalSystem/api';
        this.currentSchedule = null;
        this.schedules = [];
        this.users = [];
        this.scheduleFilter = 'active';
        this.scheduleSearchQuery = '';
        this.scheduleSortColumn = null;
        this.scheduleSortDirection = 'ascending';
        this.schedulePage = 1;
        this.schedulePageSize = 15;
        this.pendingAction = null;
        this.scheduleDisplayLimit = 15;
        this.scheduleDisplayStep = 10;
        this.scheduleTableScrollBound = false;
        this.activityPage = 1;
        this.activityPageSize = 20;
        this.activityHasNext = true;
        this.activityIsLoading = false;
        this.activityScrollBound = false;
        this.init();
    }

    displayFormErrors(form, errors) {
        // Clear previous inline errors
        if (!form) return;
        form.querySelectorAll('.field-error').forEach(el => el.remove());

        for (const [field, msgs] of Object.entries(errors || {})) {
            try {
                const input = form.querySelector(`[name="${field}"]`);
                const message = Array.isArray(msgs) ? msgs.join(', ') : String(msgs);
                if (input) {
                    const err = document.createElement('div');
                    err.className = 'field-error text-danger small mt-1';
                    err.textContent = message;
                    input.insertAdjacentElement('afterend', err);
                }
            } catch (e) {
                // ignore per-field rendering errors
            }
        }
    }

    init() {
        console.log('[ScheduleManager] Initializing...');
        this.setupEventListeners();
        this.setupActivityLazyLoading();
        this.loadSchedules();
        this.loadUsers();
        this.loadActivities(true);
        // Ensure modal event listener is set up after a short delay for DOM readiness
        setTimeout(() => this.setupModalListener(), 100);
        // Allow deep-linking directly into the override modal from COB.
        setTimeout(() => this.openOverrideModalFromQuery(), 200);
    }

    setupActivityLazyLoading() {
        const container = document.getElementById('recentActivityList');
        if (!container || this.activityScrollBound) return;

        container.addEventListener('scroll', () => {
            const threshold = 50;
            const nearBottom = container.scrollTop + container.clientHeight >= container.scrollHeight - threshold;
            if (nearBottom && this.activityHasNext && !this.activityIsLoading) {
                this.loadActivities(false);
            }
        });

        this.activityScrollBound = true;
    }

    renderActivityFooter(container, message = '') {
        if (!container) return;

        const oldFooter = container.querySelector('.recent-activity-footer');
        if (oldFooter) oldFooter.remove();

        const footer = document.createElement('div');
        footer.className = 'list-group-item border-0 px-3 py-2 text-center text-secondary recent-activity-footer';
        footer.innerHTML = `<small style="font-size: 0.65rem;">${message}</small>`;
        container.appendChild(footer);
    }

    maybeAutoFillActivityContainer(container) {
        if (!container) return;
        const hasOverflow = container.scrollHeight > container.clientHeight + 4;
        if (!hasOverflow && this.activityHasNext && !this.activityIsLoading) {
            setTimeout(() => this.loadActivities(false), 0);
        }
    }

    openOverrideModalFromQuery() {
        const url = new URL(window.location.href);
        const overrideId = url.searchParams.get('override_id');
        if (!overrideId) return;

        const modalEl = document.getElementById('overrideModal');
        if (!modalEl) return;

        const form = document.getElementById('overrideForm');
        if (form) {
            form.reset();
            form.querySelector('input[name="override_id"]').value = overrideId;
            // Could fetch details here if desired
        }

        const modal = bootstrap.Modal.getOrCreateInstance(modalEl);
        modal.show();

        url.searchParams.delete('override_id');
        window.history.replaceState({}, '', url.pathname + url.search + url.hash);
    }

    setupModalListener() {
        const createModal = document.getElementById('createScheduleModal');
        // If the template's own createSchedule initializer is present, avoid double-binding
        if (window && window.__initCreateScheduleModal) {
            console.log('[ScheduleManager] Detected template-managed createSchedule modal; skipping modal bindings.');
            return;
        }
        if (!createModal) {
            console.warn('[ScheduleManager] Create modal not found, retrying...');
            setTimeout(() => this.setupModalListener(), 500);
            return;
        }
        
        createModal.removeEventListener('show.bs.modal', this.onModalShow);
        createModal.addEventListener('show.bs.modal', (e) => {
            console.log('[ScheduleManager] Modal opening, fetching users...');
            if (window.scheduleManager) {
                window.scheduleManager.populateMemberSelects();
            }
        });

        createModal.addEventListener('hidden.bs.modal', () => {
            this.resetScheduleFormToCreate();
        });

        const swapModal = document.getElementById('swapModal');
        if (swapModal) {
            swapModal.addEventListener('show.bs.modal', () => {
                const swapDateInput = swapModal.querySelector('input[name="swap_date"]');
                if (swapDateInput && !swapDateInput.value) {
                    swapDateInput.value = new Date().toISOString().split('T')[0];
                }
                this.populateSwapOptions();
            });
        }

        this.setupDateInputValidation();

        console.log('[ScheduleManager] Modal listener set up');
    }

    /**
     * Setup real-time validation for date inputs
     */
    setupDateInputValidation() {
        const startDateInput = document.getElementById('scheduleStartDate');
        const endDateInput = document.getElementById('scheduleEndDate');
        
        if (!startDateInput || !endDateInput) return;

        const updateEndDateConstraint = () => {
            const startDate = startDateInput.value;
            if (startDate) {
                endDateInput.min = startDate;
            } else {
                endDateInput.min = '';
            }
        };

        const validateDates = () => {
            const startDateError = document.getElementById('startDateError');
            const endDateError = document.getElementById('endDateError');
            
            if (!startDateError || !endDateError) return;

            const startDate = startDateInput.value;
            const endDate = endDateInput.value;

            startDateError.textContent = '';
            endDateError.textContent = '';
            startDateError.classList.add('d-none');
            endDateError.classList.add('d-none');
            startDateInput.classList.remove('is-invalid');
            endDateInput.classList.remove('is-invalid');

            if (startDate && endDate && endDate < startDate) {
                endDateError.textContent = 'End date must be on or after the start date.';
                endDateError.classList.remove('d-none');
                endDateInput.classList.add('is-invalid');
                return false;
            }

            return true;
        };

        startDateInput.addEventListener('change', () => {
            updateEndDateConstraint();
            validateDates();
        });
        startDateInput.addEventListener('blur', () => {
            updateEndDateConstraint();
            validateDates();
        });

        endDateInput.addEventListener('change', validateDates);
        endDateInput.addEventListener('blur', validateDates);

        updateEndDateConstraint();
    }

    setupEventListeners() {
        const modalRotationType = document.getElementById('modalRotationType');
        if (modalRotationType) {
            modalRotationType.addEventListener('change', (e) => {
                const customDaysDiv = document.getElementById('modalCustomDays');
                const rotationType = e.target.value;
                if (rotationType === 'custom') {
                    if (customDaysDiv) customDaysDiv.style.display = 'block';
                } else {
                    if (customDaysDiv) customDaysDiv.style.display = 'none';
                }
                try {
                    const defaultDays = this.getRotationDefaultDays(rotationType);
                    this.applyDefaultDurations(defaultDays, true);
                } catch (err) {
                    console.error('[ScheduleManager] Error applying default durations:', err);
                }
            });
        }

        const customDaysInput = document.getElementById('customDaysInput');
        if (customDaysInput) {
            customDaysInput.addEventListener('input', (e) => {
                const days = parseInt(e.target.value) || 7;
                this.applyDefaultDurations(days, true);
            });
        }

        // If the template provides its own createSchedule modal initializer, avoid double-binding handlers
        if (!(window && window.__initCreateScheduleModal)) {
            const addMemberBtn = document.getElementById('addMember');
            if (addMemberBtn) {
                addMemberBtn.addEventListener('click', (e) => {
                    e.preventDefault();
                    this.addMemberRow();
                });
            }

            document.addEventListener('click', (e) => {
                if (e.target.classList && e.target.classList.contains('remove-member')) {
                    e.preventDefault();
                    const row = e.target.closest('.member-row');
                    if (row) row.remove();
                    this.updateMemberNumbers();
                }
            });

            const createScheduleForm = document.getElementById('createScheduleForm');
            if (createScheduleForm) {
                createScheduleForm.addEventListener('submit', (e) => {
                    if (createScheduleForm.dataset._confirmed === 'true') {
                        delete createScheduleForm.dataset._confirmed;
                        e.preventDefault();
                        this.submitCreateSchedule();
                        return;
                    }
                    e.preventDefault();
                    this.showActionConfirmation({
                        title: 'Create Schedule',
                        body: 'Create this schedule now?',
                        confirmText: 'Create Schedule',
                        confirmClass: '',
                        onConfirm: () => {
                            createScheduleForm.dataset._confirmed = 'true';
                            createScheduleForm.requestSubmit();
                        }
                    });
                });
            }

            document.addEventListener('click', (e) => {
                const openCreateModalButton = e.target.closest && e.target.closest('[data-bs-target="#createScheduleModal"]');
                if (openCreateModalButton && !e.target.closest('[data-action="edit-schedule"]')) {
                    this.resetScheduleFormToCreate();
                }
            });
        }

        const overrideForm = document.getElementById('overrideForm');
        if (overrideForm) {
            overrideForm.addEventListener('submit', (e) => {
                e.preventDefault();
                this.showActionConfirmation({
                    title: 'Apply Override',
                    body: 'Apply this override and replace the assignee for the selected dates?',
                    confirmText: 'Apply Override',
                    confirmClass: 'btn-warning',
                    onConfirm: () => this.submitCreateOverride(),
                });
            });

            const overrideModal = document.getElementById('overrideModal');
            if (overrideModal) {
                overrideModal.addEventListener('hidden.bs.modal', () => {
                    overrideForm.reset();
                    const overrideIdField = overrideForm.querySelector('input[name="override_id"]');
                    if (overrideIdField) overrideIdField.value = '';
                });
            }

            const overrideScheduleSelect = overrideForm.querySelector('select[name="schedule"]');
            const overrideStartDate = overrideForm.querySelector('input[name="start_date"]');
            const overrideEndDate = overrideForm.querySelector('input[name="end_date"]');

            [overrideScheduleSelect, overrideStartDate, overrideEndDate].forEach((element) => {
                if (!element) return;
                element.addEventListener('change', () => this.refreshOverrideCoverage());
                element.addEventListener('input', () => this.refreshOverrideCoverage());
            });
        }

        const swapForm = document.getElementById('swapForm');
        if (swapForm) {
            const hasNewSwapFlow = Boolean(
                swapForm.querySelector('select[name="user_a_id"]') ||
                swapForm.querySelector('select[name="user_b_id"]') ||
                document.getElementById('swapPreviewBtn')
            );
            if (!hasNewSwapFlow) {
                swapForm.addEventListener('submit', (e) => {
                    e.preventDefault();
                    this.submitSwapRequest();
                });
            }
        }

        document.addEventListener('click', (e) => {
            const actionButton = e.target.closest && e.target.closest('[data-action]');
            if (!actionButton) return;
            const row = actionButton.closest && actionButton.closest('[data-schedule-id]');
            const scheduleId = row && row.dataset ? row.dataset.scheduleId : null;
            if (!scheduleId) return;
            const action = actionButton.dataset.action;
            if (action === 'edit-schedule') { this.loadScheduleForEdit(scheduleId); return; }
            if (action === 'pause-schedule') { this.pauseSchedule(scheduleId); return; }
            if (action === 'resume-schedule') { this.resumeSchedule(scheduleId); return; }
            if (action === 'delete-schedule') { this.deleteSchedule(scheduleId); return; }
            if (action === 'export-schedule') {
                const exportUrl = window.scheduleExportExcelUrl || '/schedules/export/excel/';
                window.location.href = `${exportUrl}?schedule_id=${encodeURIComponent(scheduleId)}`;
            }
        });

        const confirmActionButton = document.getElementById('scheduleActionConfirmBtn');
        if (confirmActionButton) {
            confirmActionButton.addEventListener('click', () => {
                if (!this.pendingAction) return;
                const action = this.pendingAction;
                this.pendingAction = null;
                const modal = bootstrap.Modal.getInstance(document.getElementById('scheduleActionConfirmModal'));
                if (modal) modal.hide();
                action();
            });
        }

        const confirmModal = document.getElementById('scheduleActionConfirmModal');
        if (confirmModal) {
            confirmModal.addEventListener('hidden.bs.modal', () => { this.pendingAction = null; });
        }

        const statusFilter = document.getElementById('scheduleStatusFilter');
        if (statusFilter && !window.__schedulesTableComponentReady) {
            statusFilter.addEventListener('change', () => {
                const filter = statusFilter.value || 'active';
                this.scheduleFilter = filter;
                this.schedulePage = 1;
                this.renderSchedulesTable();
            });
        }

        document.addEventListener('schedule-table-edit', (event) => {
            const scheduleId = event.detail && event.detail.scheduleId;
            if (scheduleId) this.loadScheduleForEdit(scheduleId);
        });

        document.addEventListener('schedule-filter-change', (event) => {
            const detail = event.detail || {};
            this.scheduleFilter = detail.status || 'active';
            this.scheduleSearchQuery = detail.query || '';
            this.schedulePage = 1;
            this.renderSchedulesTable();
        });

        document.addEventListener('schedule-sort-change', (event) => {
            const detail = event.detail || {};
            this.scheduleSortColumn = detail.col || null;
            this.scheduleSortDirection = detail.dir || 'ascending';
            this.schedulePage = 1;
            this.renderSchedulesTable();
        });

        document.addEventListener('click', (e) => {
            const paginationButton = e.target.closest && e.target.closest('[data-schedule-page]');
            if (!paginationButton) return;
            const requestedPage = Number(paginationButton.dataset.schedulePage);
            if (!Number.isInteger(requestedPage)) return;
            e.preventDefault();
            this.goToSchedulePage(requestedPage);
        });

        document.addEventListener('schedule-data-changed', (event) => {
            if (event && event.detail && event.detail.source === 'schedule-manager') return;
            console.log('[ScheduleManager] External schedule-data-changed received, reloading schedules.');
            this.loadSchedules();
        });

        document.addEventListener('schedule-reload-stats', () => {
            console.log('[ScheduleManager] schedule-reload-stats received, reloading schedules.');
            this.loadSchedules();
        });
    }
    

        
    /**
     * Load all active schedules
     */
    async loadSchedules() {
        try {
            console.log('[ScheduleManager] Loading schedules...');
            const response = await fetch(`${this.baseUrl}/schedules/?status=all`);
            const data = await response.json();

            if (data.success) {
                this.schedules = Array.isArray(data.schedules) ? data.schedules : [];
                this.scheduleDisplayLimit = 15;
                this.schedulePage = 1;
                this.renderSchedulesTable();
                this.populateScheduleSelects();
                this.loadRotationSequence();
                this.updateStats();
                this.schedulePage = 1;
                // Notify other UI components (e.g. FullCalendar) to refresh their data.
                document.dispatchEvent(new CustomEvent('schedule-data-changed', { detail: { source: 'schedule-manager' } }));
                console.log('[ScheduleManager] Schedules loaded:', this.schedules.length);
            } else {
                console.warn('[ScheduleManager] Failed to load schedules:', data.error);
                this.schedules = [];
                this.renderSchedulesTable();
                this.updateStats();
            }
        } catch (error) {
            console.error('[ScheduleManager] Error loading schedules:', error);
            this.schedules = [];
            this.renderSchedulesTable();
            this.updateStats();
        }
        
        // Always populate member selects
        console.log('[ScheduleManager] Calling populateMemberSelects from loadSchedules...');
        this.populateMemberSelects();
    }

    /**
     * Load all authorized users
     */
    async loadUsers() {
        try {
            console.log('[ScheduleManager] Loading users...');
            const response = await fetch(`${this.baseUrl}/users/`, {
                headers: {
                    'X-CSRFToken': this.getCookie('csrftoken'),
                    'Accept': 'application/json',
                },
                credentials: 'same-origin',
            });

            if (!response.ok) {
                const text = await response.text();
                console.error(`Failed to load users: ${response.status} ${response.statusText}`, text);
                return;
            }

            const data = await response.json();
            
            if (data.success) {
                this.users = data.users || [];
                console.log('[ScheduleManager] Users loaded:', this.users.length);
            } else {
                console.warn('[ScheduleManager] Failed to load users:', data.error);
            }
        } catch (error) {
            console.error('[ScheduleManager] Error loading users:', error);
        }
    }

    /**
     * Render schedules in the active schedules table
     */
    renderSchedulesTable() {
        // schedules-table.html now owns #schedulesTableBody — don't race it.
        if (window.__schedulesTableComponentReady) return;
        const tbody = document.getElementById('schedulesTableBody');
        if (!tbody) return;

        const query = (this.scheduleSearchQuery || '').trim().toLowerCase();
        let filteredSchedules = this.schedules.filter((schedule) => {
            if (this.scheduleFilter === 'active' && !schedule.is_active) return false;
            if (this.scheduleFilter === 'paused' && schedule.is_active) return false;

            if (query) {
                const haystack = [
                    schedule.name,
                    schedule.description,
                    schedule.current_member?.user?.full_name,
                    schedule.next_member?.user?.full_name,
                    schedule.rotation_type
                ].filter(Boolean).join(' ').toLowerCase();

                if (!haystack.includes(query)) {
                    return false;
                }
            }

            return true;
        });

        if (this.scheduleSortColumn) {
            const dir = this.scheduleSortDirection === 'descending' ? -1 : 1;
            filteredSchedules.sort((a, b) => {
                const sortValue = (schedule) => {
                    if (this.scheduleSortColumn === 'duration') {
                        return schedule.current_member?.duration_days ?? 0;
                    }
                    if (this.scheduleSortColumn === 'status') {
                        return schedule.is_completed ? 2 : schedule.is_active ? 0 : 1;
                    }
                    return (schedule.name || '').toLowerCase();
                };

                const aValue = sortValue(a);
                const bValue = sortValue(b);

                if (typeof aValue === 'string' && typeof bValue === 'string') {
                    return aValue.localeCompare(bValue) * dir;
                }

                return (aValue - bValue) * dir;
            });
        }

        const totalPages = Math.max(1, Math.ceil(filteredSchedules.length / this.schedulePageSize));
        if (this.schedulePage > totalPages) {
            this.schedulePage = totalPages;
        }

        const startIndex = (this.schedulePage - 1) * this.schedulePageSize;
        const visibleSchedules = filteredSchedules.slice(startIndex, startIndex + this.schedulePageSize);

        if (filteredSchedules.length === 0) {
            const emptyLabel = this.scheduleFilter === 'paused' ? 'paused schedules' : 'active schedules';
            tbody.innerHTML = `
                <tr>
                    <td colspan="7" class="text-center py-3 text-secondary">
                        <i class="ti ti-inbox"></i> No ${emptyLabel} yet
                    </td>
                </tr>
            `;
            this.updateScheduleSummary(0, 0, 0, 1);
            return;
        }

        tbody.innerHTML = visibleSchedules.map(schedule => `
            <tr data-schedule-id="${schedule.id}">
                <td class="ps-3">
                    <span class="fw-medium" style="font-size: 0.75rem;">${schedule.name}</span>
                    <small class="text-secondary d-block" style="font-size: 0.6rem;">${schedule.description || 'No description'}</small>
                </td>
                <td>
                    ${schedule.current_member ? `
                        <div class="d-flex align-items-center gap-1">
                            <div class="user-avatar-sm bg-primary rounded-circle text-white" style="width: 24px; height: 24px; font-size: 0.6rem;">
                                ${this.getInitials(schedule.current_member.user.full_name)}
                            </div>
                            <div>
                                <span class="fw-medium" style="font-size: 0.7rem;">${schedule.current_member.user.full_name}</span>
                                <small class="text-secondary d-block" style="font-size: 0.55rem;">On duty</small>
                            </div>
                        </div>
                    ` : '<span class="text-secondary">No member</span>'}
                </td>
                <td style="font-size: 0.7rem;">
                    ${schedule.next_member ? `
                        <div class="d-flex align-items-center gap-1">
                            <div class="user-avatar-sm bg-secondary rounded-circle text-white" style="width: 24px; height: 24px; font-size: 0.6rem;">
                                ${this.getInitials(schedule.next_member.user.full_name)}
                            </div>
                            <div>
                                <span class="fw-medium" style="font-size: 0.7rem;">${schedule.next_member.user.full_name}</span>
                                <small class="text-secondary d-block" style="font-size: 0.55rem;">Coming up</small>
                            </div>
                        </div>
                    ` : 'N/A'}
                </td>
                <td><span class="badge bg-primary bg-opacity-10 text-primary" style="font-size: 0.6rem;">${schedule.rotation_type}</span></td>
                <td style="font-size: 0.7rem;">${schedule.current_member?.duration_days || '-'} days</td>
                <td>
                    ${schedule.is_completed ? `
                        <span class="badge bg-success-subtle text-success" style="font-size: 0.6rem;">Completed</span>
                    ` : `
                        <span class="d-flex align-items-center gap-1" style="font-size: 0.65rem;">
                            <span class="live-dot-sm ${schedule.is_active ? 'bg-success' : 'bg-warning'} rounded-circle"></span>
                            ${schedule.is_active ? 'Active' : 'Paused'}
                        </span>
                    `}
                </td>
                <td class="text-end pe-3">
                    <div class="flex items-center gap-1">
                        <button class="rounded-none border border-emerald-300 bg-emerald-50 px-1.5 py-0.5 text-[11px] text-emerald-700 transition-colors hover:border-emerald-400 hover:bg-emerald-100" title="Export Excel" data-action="export-schedule">
                            <i class="ti ti-file-excel" style="font-size: 0.7rem;"></i>
                        </button>
                        ${schedule.is_completed ? `
                            <span class="text-secondary small align-self-center ms-2">Locked</span>
                        ` : `
                            <button class="rounded-none border border-zinc-300 bg-white px-1.5 py-0.5 text-[11px] text-zinc-700 transition-colors hover:border-zinc-400 hover:bg-zinc-50 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-300 dark:hover:bg-zinc-800" title="Edit" data-action="edit-schedule">
                                <i class="ti ti-edit" style="font-size: 0.7rem;"></i>
                            </button>
                            <button class="rounded-none border px-1.5 py-0.5 text-[11px] transition-colors ${schedule.is_active ? 'border-zinc-300 bg-white text-zinc-700 hover:border-zinc-400 hover:bg-zinc-50 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-300 dark:hover:bg-zinc-800' : 'border-emerald-300 bg-emerald-50 text-emerald-700 hover:border-emerald-400 hover:bg-emerald-100 dark:border-emerald-900/60 dark:bg-emerald-950/30 dark:text-emerald-300 dark:hover:bg-emerald-950/50'}" title="${schedule.is_active ? 'Pause' : 'Resume'}" data-action="${schedule.is_active ? 'pause-schedule' : 'resume-schedule'}">
                                <i class="ti ${schedule.is_active ? 'ti-player-pause' : 'ti-player-play'}" style="font-size: 0.7rem;"></i>
                            </button>
                            <button class="rounded-none border border-red-300 bg-red-50 px-1.5 py-0.5 text-[11px] text-red-700 transition-colors hover:border-red-400 hover:bg-red-100 dark:border-red-900/60 dark:bg-red-950/30 dark:text-red-300 dark:hover:bg-red-950/50" title="Delete" data-action="delete-schedule">
                                <i class="ti ti-trash" style="font-size: 0.7rem;"></i>
                            </button>
                        `}
                    </div>
                </td>
            </tr>
        `).join('');

        this.updateScheduleSummary(filteredSchedules.length, startIndex + 1, startIndex + visibleSchedules.length, totalPages);
    }

    /**
     * Update the schedules footer count to match the current filter.
     */
    updateScheduleSummary(filteredCount, startIndex, endIndex, totalPages) {
        const summary = document.getElementById('scheduleSummaryText');
        if (!summary) return;

        if (filteredCount === 0) {
            summary.textContent = '0 of 0 schedules';
        } else {
            summary.textContent = `${startIndex}–${endIndex} of ${filteredCount} schedules`;
        }

        this.renderSchedulePagination(totalPages);
    }

    renderSchedulePagination(totalPages) {
        const container = document.getElementById('schedulePaginationContainer');
        if (!container) return;

        if (totalPages <= 1) {
            container.innerHTML = '';
            return;
        }

        const current = Math.min(Math.max(this.schedulePage, 1), totalPages);
        const pageButtons = [];

        const addPageButton = (page) => {
            const isActive = page === current;
            pageButtons.push(`
                <button type="button" class="rounded-none border px-2 py-0.5 text-xs ${isActive ? 'border-orange-700 bg-orange-700 text-white' : 'border-zinc-300 bg-white text-zinc-700 hover:border-zinc-400 hover:bg-zinc-50 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-300 dark:hover:bg-zinc-800'}" data-schedule-page="${page}" ${isActive ? 'disabled' : ''}>
                    ${page}
                </button>
            `);
        };

        const shouldShowEllipsisBefore = current > 3;
        const shouldShowEllipsisAfter = current < totalPages - 2;

        if (current > 1) {
            pageButtons.push(`<button type="button" class="rounded-none border border-zinc-300 bg-white px-2 py-0.5 text-xs text-zinc-700 hover:border-zinc-400 hover:bg-zinc-50 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-300 dark:hover:bg-zinc-800" data-schedule-page="${current - 1}">← Prev</button>`);
        } else {
            pageButtons.push(`<button type="button" class="rounded-none border border-zinc-200 bg-zinc-100 px-2 py-0.5 text-xs text-zinc-400 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-600" disabled>← Prev</button>`);
        }

        addPageButton(1);
        if (shouldShowEllipsisBefore) {
            pageButtons.push('<span class="text-2xs text-text-muted px-1">…</span>');
        }

        const startPage = Math.max(2, current - 1);
        const endPage = Math.min(totalPages - 1, current + 1);
        for (let page = startPage; page <= endPage; page += 1) {
            addPageButton(page);
        }

        if (shouldShowEllipsisAfter) {
            pageButtons.push('<span class="text-2xs text-text-muted px-1">…</span>');
        }

        if (totalPages > 1) {
            addPageButton(totalPages);
        }

        if (current < totalPages) {
            pageButtons.push(`<button type="button" class="rounded-none border border-zinc-300 bg-white px-2 py-0.5 text-xs text-zinc-700 hover:border-zinc-400 hover:bg-zinc-50 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-300 dark:hover:bg-zinc-800" data-schedule-page="${current + 1}">Next →</button>`);
        } else {
            pageButtons.push(`<button type="button" class="rounded-none border border-zinc-200 bg-zinc-100 px-2 py-0.5 text-xs text-zinc-400 dark:border-zinc-800 dark:bg-zinc-900 dark:text-zinc-600" disabled>Next →</button>`);
        }

        container.innerHTML = pageButtons.join('');
    }

    goToSchedulePage(page) {
        const totalPages = Math.max(1, Math.ceil((this.schedules || []).filter((schedule) => {
            if (this.scheduleFilter === 'active' && !schedule.is_active) return false;
            if (this.scheduleFilter === 'paused' && schedule.is_active) return false;

            const query = (this.scheduleSearchQuery || '').trim().toLowerCase();
            if (!query) return true;

            const haystack = [
                schedule.name,
                schedule.description,
                schedule.current_member?.user?.full_name,
                schedule.next_member?.user?.full_name,
                schedule.rotation_type
            ].filter(Boolean).join(' ').toLowerCase();

            return haystack.includes(query);
        }).length / this.schedulePageSize));

        if (page < 1) page = 1;
        if (page > totalPages) page = totalPages;
        if (page === this.schedulePage) return;
        this.schedulePage = page;
        this.renderSchedulesTable();
    }

    /**
     * Lazy-load the next batch of schedules into the table.
     */
    loadMoreSchedules() {
        const currentLimit = this.scheduleDisplayLimit;
        this.scheduleDisplayLimit += this.scheduleDisplayStep;
        if (this.scheduleDisplayLimit !== currentLimit) {
            this.renderSchedulesTable();
        }
    }

    /**
     * Toggle the compact load-more icon in the schedules footer.
     */
    updateLoadMoreButton(filteredCount) {
        const button = document.getElementById('loadMoreSchedulesBtn');
        if (!button) return;

        const shouldShow = filteredCount > this.scheduleDisplayLimit;
        button.classList.toggle('d-none', !shouldShow);

        button.onclick = shouldShow ? () => this.loadMoreSchedules() : null;
    }

    /**
     * Enable scroll-based lazy loading for the schedules table.
     */
    setupScheduleLazyLoading() {
        const scrollContainer = document.querySelector('.schedule-table-scroll');
        if (!scrollContainer || this.scheduleTableScrollBound) return;

        scrollContainer.addEventListener('scroll', () => {
            const nearBottom = scrollContainer.scrollTop + scrollContainer.clientHeight >= scrollContainer.scrollHeight - 80;
            if (!nearBottom) return;

            const totalSchedules = this.schedules.filter((schedule) => {
                if (this.scheduleFilter === 'active') return !!schedule.is_active;
                if (this.scheduleFilter === 'paused') return !schedule.is_active;
                return true;
            }).length;

            if (this.scheduleDisplayLimit < totalSchedules) {
                this.loadMoreSchedules();
            }
        }, { passive: true });

        this.scheduleTableScrollBound = true;
    }

    /**
     * Populate schedule selector dropdowns in modals
     */
    populateScheduleSelects() {
        const selects = document.querySelectorAll('select[name="schedule"], select.schedule-select');
        selects.forEach(select => {
            const currentValue = select.value;
            select.innerHTML = this.schedules
                .filter((schedule) => !schedule.is_completed)
                .map(s => `
                    <option value="${s.id}">${s.name} (${s.current_member?.user?.full_name || 'Unassigned'})</option>
                `)
                .join('');
            if (currentValue) select.value = currentValue;
        });
    }

    /**
     * Add a new member row to the schedule form
     */
    addMemberRow() {
        const memberSequence = document.getElementById('memberSequence');
        if (!memberSequence) return;

        const count = memberSequence.querySelectorAll('.member-row').length + 1;
        const row = document.createElement('div');
        row.className = 'member-row min-w-[30rem] grid grid-cols-[2rem_minmax(14rem,1fr)_6.75rem_2.25rem] items-center gap-2 border-b border-zinc-200 pb-2 last:border-b-0 last:pb-0 dark:border-zinc-800';
        
        // Get current rotation type to set default duration
        let rotationType = 'weekly';
        const rotationTypeSelect = document.querySelector('#createScheduleForm select[name="rotation_type"]');
        if (rotationTypeSelect && rotationTypeSelect.value) {
            rotationType = rotationTypeSelect.value;
        }
        const defaultDays = this.getRotationDefaultDays(rotationType);
        
        row.innerHTML = `
            <span class="member-index flex h-6 w-6 shrink-0 items-center justify-center rounded-none border border-zinc-300 bg-zinc-100 text-[11px] font-extrabold text-zinc-600 dark:border-zinc-700 dark:bg-zinc-800 dark:text-zinc-300">${count}</span>
            <select class="min-h-9 min-w-0 rounded-none border border-zinc-300 bg-white px-2.5 py-1.5 text-xs text-zinc-800 focus:border-orange-500 focus:outline-none focus:ring-1 focus:ring-orange-500/20 dark:border-zinc-700 dark:bg-zinc-800 dark:text-zinc-200" name="user[]">
                <option value="">Select team member...</option>
            </select>
            <div class="flex w-full shrink-0 items-center gap-1.5">
                <input type="number" class="min-h-9 w-full rounded-none border border-zinc-300 bg-white px-2 py-1 text-center text-xs text-zinc-800 focus:border-orange-500 focus:outline-none focus:ring-1 focus:ring-orange-500/20 dark:border-zinc-700 dark:bg-zinc-800 dark:text-zinc-200" name="duration_days[]" value="${defaultDays}" min="1" aria-label="Duration in days">
                <span class="whitespace-nowrap text-[11px] text-zinc-500 dark:text-zinc-400">days</span>
            </div>
            <button class="flex h-9 w-9 shrink-0 items-center justify-center rounded-none border border-red-300 bg-red-50 text-[11px] font-semibold text-red-700 transition-colors hover:border-red-400 hover:bg-red-100 dark:border-red-900/60 dark:bg-red-950/30 dark:text-red-300 dark:hover:bg-red-950/50" type="button" aria-label="Remove member">×</button>
        `;

        memberSequence.appendChild(row);
        this.populateMemberSelects();
    }
    
    /**
     * Update member numbers after adding/removing rows
     */
    updateMemberNumbers() {
        const rows = document.querySelectorAll('.member-row');
        rows.forEach((row, index) => {
            const badge = row.querySelector('.member-index, .badge');
            if (badge) badge.textContent = index + 1;
        });
    }

    /**
     * Populate member select dropdowns (fetch from available users)
     */
    async populateMemberSelects() {
        // If users are already loaded, use them
        if (this.users.length > 0) {
            this.populateUserDropdowns(this.users);
            return;
        }
        
        try {
            // Fetch available users from backend
            const response = await fetch(`${this.baseUrl}/users/`, {
                headers: {
                    'X-CSRFToken': this.getCookie('csrftoken'),
                    'Accept': 'application/json',
                },
                credentials: 'same-origin',
            });

            if (!response.ok) {
                const text = await response.text();
                console.error(`Failed to load users: ${response.status} ${response.statusText}`, text);
                return;
            }

            const data = await response.json();
            
            if (!data.success) {
                console.error('[ScheduleManager] API returned success=false', data.error);
                return;
            }

            const users = data.users || [];
            this.users = users;
            console.log(`[ScheduleManager] Loaded ${users.length} users for schedule assignment`);
            
            this.populateUserDropdowns(users);

        } catch (error) {
            console.error('Error populating user selects:', error);
        }
    }
    
    /**
     * Populate user dropdowns with loaded users
     */
    populateUserDropdowns(users) {
        const authorizedUsers = (users || []).filter(user => user && user.id && user.first_name !== undefined);

        // Update member selects (clear and repopulate)
        const memberSelects = document.querySelectorAll('select[name="user[]"]');
        memberSelects.forEach(select => {
            const currentValue = select.value;
            const currentLabel = select.dataset.currentLabel || select.options[select.selectedIndex]?.textContent || '';
            select.innerHTML = '<option value="">Select team member...</option>';
            
            if (authorizedUsers.length === 0) {
                const noOpt = document.createElement('option');
                noOpt.value = '';
                noOpt.textContent = 'No authorized users';
                noOpt.disabled = true;
                select.appendChild(noOpt);
            } else {
                authorizedUsers.forEach(user => {
                    const option = document.createElement('option');
                    option.value = user.id;
                    option.textContent = [user.first_name, user.last_name].filter(Boolean).join(' ') || user.username || 'User';
                    if (user.email) {
                        option.textContent += ` (${user.email})`;
                    }
                    select.appendChild(option);
                });
            }

            // Restore value only when it is still authorized.
            if (currentValue && authorizedUsers.some(u => u.id === currentValue)) {
                select.value = currentValue;
            } else {
                select.value = '';
            }
        });

        const eodSelect = document.querySelector('select[name="eod_support_officer"]');
        if (eodSelect) {
            const currentValue = eodSelect.value;
            eodSelect.innerHTML = '<option value="">Select one officer...</option>';

            if (authorizedUsers.length === 0) {
                const noOpt = document.createElement('option');
                noOpt.value = '';
                noOpt.textContent = 'No authorized users';
                noOpt.disabled = true;
                eodSelect.appendChild(noOpt);
            } else {
                authorizedUsers.forEach(user => {
                    const option = document.createElement('option');
                    option.value = user.id;
                    option.textContent = [user.first_name, user.last_name].filter(Boolean).join(' ') || user.username || 'User';
                    if (user.email) {
                        option.textContent += ` (${user.email})`;
                    }
                    eodSelect.appendChild(option);
                });
            }

            if (currentValue && authorizedUsers.some(u => u.id === currentValue)) {
                eodSelect.value = currentValue;
            } else {
                eodSelect.value = '';
            }
        }

        // Update override user selects (clear and repopulate)
        const overrideSelects = document.querySelectorAll('#overrideModal select[name*="user"]');
        overrideSelects.forEach(select => {
            const currentValue = select.value;
            select.innerHTML = '<option value="">Select user...</option>';
            
            authorizedUsers.forEach(user => {
                const option = document.createElement('option');
                option.value = user.id;
                option.textContent = [user.first_name, user.last_name].filter(Boolean).join(' ') || user.username || 'User';
                if (user.email) {
                    option.textContent += ` (${user.email})`;
                }
                select.appendChild(option);
            });
            
            // Restore value if still valid
            if (currentValue && authorizedUsers.some(u => u.id === currentValue)) {
                select.value = currentValue;
            } else {
                select.value = '';
            }
        });
    }

    /**
     * Populate swap modal member dropdowns from upcoming schedule events.
     */
    async populateSwapOptions() {
        const modal = document.getElementById('swapModal');
        if (!modal) return;

        const selectA = modal.querySelector('select[name="member_a"]');
        const selectB = modal.querySelector('select[name="member_b"]');
        if (!selectA || !selectB) return;

        const prevA = selectA.value;
        const prevB = selectB.value;

        selectA.innerHTML = '<option value="">Select user...</option>';
        selectB.innerHTML = '<option value="">Select user...</option>';

        const start = new Date();
        const end = new Date();
        end.setDate(end.getDate() + 60);
        const startStr = start.toISOString().split('T')[0];
        const endStr = end.toISOString().split('T')[0];

        const candidates = new Map();

        try {
            const response = await fetch(`${this.baseUrl}/calendar-events/?start=${startStr}&end=${endStr}&include_holidays=false`, {
                headers: {
                    'Accept': 'application/json',
                    'X-CSRFToken': this.getCookie('csrftoken'),
                },
                credentials: 'same-origin',
            });

            const data = await response.json();
            if (data.success) {
                const formatRange = (startDate, endDate) => {
                    const startObj = new Date(`${startDate}T00:00:00`);
                    const endObj = new Date(`${endDate}T00:00:00`);
                    endObj.setDate(endObj.getDate() - 1); // FullCalendar end is exclusive
                    const opts = { month: 'short', day: 'numeric' };
                    return `${startObj.toLocaleDateString(undefined, opts)}-${endObj.toLocaleDateString(undefined, opts)}`;
                };

                (data.events || []).forEach(event => {
                    if (!event || !event.id || !String(event.id).startsWith('schedule_')) return;
                    const parts = String(event.id).split('_');
                    if (parts.length < 4) return;
                    const memberId = parts[2];
                    if (candidates.has(memberId)) return;

                    const label = `${event.title} (${formatRange(event.start, event.end)})`;
                    candidates.set(memberId, { id: memberId, label });
                });
            }
        } catch (error) {
            console.error('[ScheduleManager] Error loading swap options from events:', error);
        }

        // Fallback to current/next members from loaded schedules if event fetch yielded no candidates
        if (candidates.size === 0) {
            this.schedules.forEach(schedule => {
                    if (schedule.is_completed) return;
                if (schedule.current_member?.id && !candidates.has(schedule.current_member.id)) {
                    candidates.set(schedule.current_member.id, {
                        id: schedule.current_member.id,
                        label: `${schedule.current_member.user.full_name} (${schedule.name})`
                    });
                }
                if (schedule.next_member?.id && !candidates.has(schedule.next_member.id)) {
                    candidates.set(schedule.next_member.id, {
                        id: schedule.next_member.id,
                        label: `${schedule.next_member.user.full_name} (${schedule.name})`
                    });
                }
            });
        }

        candidates.forEach(candidate => {
            const optA = document.createElement('option');
            optA.value = candidate.id;
            optA.textContent = candidate.label;
            selectA.appendChild(optA);

            const optB = document.createElement('option');
            optB.value = candidate.id;
            optB.textContent = candidate.label;
            selectB.appendChild(optB);
        });

        if (prevA && candidates.has(prevA)) selectA.value = prevA;
        if (prevB && candidates.has(prevB)) selectB.value = prevB;
    }

    /**
     * Submit create schedule form
     */
    async submitCreateSchedule() {
        const form = document.getElementById('createScheduleForm');
        if (!form) return;

        if (this.currentSchedule && this.currentSchedule.is_edit_locked) {
            this.showError('This schedule has ended and can no longer be edited.');
            return;
        }

        const formData = new FormData(form);
        
        // Extract members from form
        const users = formData.getAll('user[]');
        const durations = formData.getAll('duration_days[]');
        
        console.log('[ScheduleManager] Form submission - Raw form data:', {
            users: users,
            durations: durations,
            totalUsers: users.length,
            totalDurations: durations.length,
        });
        
        const members = users.map((user, idx) => ({
            user: user,
            order: idx + 1,
            duration_days: parseInt(durations[idx] || 7),
            is_backup: false,
        })).filter(m => m.user && m.user !== '' && m.user !== 'Select team member...');

        const eodSupportOfficer = formData.get('eod_support_officer');

        console.log('[ScheduleManager] Filtered members to submit:', members);

        const scheduleData = {
            name: formData.get('name'),
            description: formData.get('description') || '',
            start_date: formData.get('start_date'),
            end_date: formData.get('end_date') || null,
            rotation_type: formData.get('rotation_type'),
            rotation_interval: parseInt(formData.get('rotation_interval') || 1),
            auto_rotate: formData.has('auto_rotate'),
            skip_weekends: formData.has('skip_weekends'),
            skip_holidays: formData.has('skip_holidays'),
            holiday_country: 'MW',
            eod_support_officer: eodSupportOfficer || null,
            is_active: true,
            members: members,
        };

        console.log('[ScheduleManager] Schedule data to submit:', scheduleData);

        if (!scheduleData.name || !scheduleData.start_date || !scheduleData.end_date) {
            this.showError('Schedule name, start date, and end date are required');
            return;
        }

        if (new Date(scheduleData.end_date) < new Date(scheduleData.start_date)) {
            this.showError('End date must be on or after start date');
            return;
        }

        if (members.length === 0) {
            this.showError('At least one team member is required');
            return;
        }

        try {
            const isEditMode = !!(this.currentSchedule && this.currentSchedule.id);
            const endpoint = isEditMode
                ? `${this.baseUrl}/schedules/${this.currentSchedule.id}/`
                : `${this.baseUrl}/schedules/create/`;

            const response = await fetch(endpoint, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': this.getCookie('csrftoken'),
                },
                body: JSON.stringify(scheduleData),
            });

            const data = await response.json();
            console.log('[ScheduleManager] Create response:', data);

            if (data.success) {
                this.showSuccess(data.message || (isEditMode ? 'Schedule updated successfully' : 'Schedule created successfully'));
                // Close modal
                if (window.hideScheduleModal) {
                    window.hideScheduleModal('createScheduleModal');
                } else if (window.bootstrap) {
                    const modal = bootstrap.Modal.getInstance(document.getElementById('createScheduleModal'));
                    if (modal) modal.hide();
                }
                // Reload schedules
                this.loadSchedules();
                this.loadActivities();
                this.resetScheduleFormToCreate();
            } else {
                const firstFieldErrors = data.errors ? Object.values(data.errors)[0] : null;
                const memberError = data.member_errors ? JSON.stringify(data.member_errors) : null;
                const message = data.error || (Array.isArray(firstFieldErrors) ? firstFieldErrors[0] : null) || memberError;
                console.error('[ScheduleManager] Schedule save failed:', data.error || data.errors);
                this.showError(message || (isEditMode ? 'Failed to update schedule' : 'Failed to create schedule'));
            }
        } catch (error) {
            console.error('Error saving schedule:', error);
            this.showError('Failed to save schedule');
        }
    }

    /**
     * Pause an active schedule.
     */
    async pauseSchedule(scheduleId) {
        const schedule = this.schedules.find((item) => item.id === scheduleId);
        const name = schedule?.name || 'this schedule';

        this.showActionConfirmation({
            title: 'Pause Schedule',
            body: `Pause <strong>${name}</strong>? This will move it to the Paused list.`,
            confirmText: 'Pause',
            confirmClass: 'btn-warning',
            onConfirm: async () => {
                try {
                    const response = await fetch(`${this.baseUrl}/schedules/${scheduleId}/pause/`, {
                        method: 'POST',
                        headers: {
                            'X-CSRFToken': this.getCookie('csrftoken'),
                        },
                    });

                    const data = await response.json();
                    if (data.success) {
                        this.showSuccess(data.message || 'Schedule paused successfully');
                        this.loadSchedules();
                        this.loadActivities();
                    } else {
                        this.showError(data.error || 'Failed to pause schedule');
                    }
                } catch (error) {
                    console.error('[ScheduleManager] Error pausing schedule:', error);
                    this.showError('Failed to pause schedule');
                }
            },
        });
    }

    /**
     * Resume a paused schedule.
     */
    async resumeSchedule(scheduleId) {
        const schedule = this.schedules.find((item) => item.id === scheduleId);
        const name = schedule?.name || 'this schedule';

        this.showActionConfirmation({
            title: 'Resume Schedule',
            body: `Resume <strong>${name}</strong>? This will return it to the Active list.`,
            confirmText: 'Resume',
            confirmClass: 'btn-success',
            onConfirm: async () => {
                try {
                    const response = await fetch(`${this.baseUrl}/schedules/${scheduleId}/resume/`, {
                        method: 'POST',
                        headers: {
                            'X-CSRFToken': this.getCookie('csrftoken'),
                        },
                    });

                    const data = await response.json();
                    if (data.success) {
                        this.showSuccess(data.message || 'Schedule resumed successfully');
                        this.loadSchedules();
                        this.loadActivities();
                    } else {
                        this.showError(data.error || 'Failed to resume schedule');
                    }
                } catch (error) {
                    console.error('[ScheduleManager] Error resuming schedule:', error);
                    this.showError('Failed to resume schedule');
                }
            },
        });
    }

    /**
     * Delete a schedule.
     */
    async deleteSchedule(scheduleId) {
        const schedule = this.schedules.find((item) => item.id === scheduleId);
        const name = schedule?.name || 'this schedule';

        this.showActionConfirmation({
            title: 'Delete Schedule',
            body: `Delete <strong>${name}</strong> schedule? This action cannot be undone.`,
            confirmText: 'Delete',
            confirmClass: 'btn-danger',
            onConfirm: async () => {
                try {
                    const response = await fetch(`${this.baseUrl}/schedules/${scheduleId}/delete/`, {
                        method: 'POST',
                        headers: {
                            'X-CSRFToken': this.getCookie('csrftoken'),
                        },
                    });

                    const data = await response.json();
                    if (data.success) {
                        this.showSuccess(data.message || 'Schedule deleted successfully');
                        this.loadSchedules();
                        this.loadActivities();
                    } else {
                        this.showError(data.error || 'Failed to delete schedule');
                    }
                } catch (error) {
                    console.error('[ScheduleManager] Error deleting schedule:', error);
                    this.showError('Failed to delete schedule');
                }
            },
        });
    }

    /**
     * Show a reusable confirmation modal for schedule actions.
     */
    showActionConfirmation({ title, body, confirmText, confirmClass, onConfirm }) {
        const modalEl = document.getElementById('scheduleActionConfirmModal');
        if (!modalEl) {
            return;
        }

        const modalTitle = document.getElementById('scheduleActionConfirmTitle');
        const modalBody = document.getElementById('scheduleActionConfirmBody');
        const modalButton = document.getElementById('scheduleActionConfirmBtn');
        const confirmStyles = {
            'btn-primary': 'border-orange-700 bg-orange-700 text-white hover:border-orange-800 hover:bg-orange-800 dark:border-orange-600 dark:bg-orange-600 dark:hover:border-orange-500 dark:hover:bg-orange-500',
            'btn-success': 'border-emerald-700 bg-emerald-700 text-white hover:border-emerald-800 hover:bg-emerald-800 dark:border-emerald-600 dark:bg-emerald-600 dark:hover:border-emerald-500 dark:hover:bg-emerald-500',
            'btn-warning': 'border-amber-700 bg-amber-700 text-white hover:border-amber-800 hover:bg-amber-800 dark:border-amber-600 dark:bg-amber-600 dark:hover:border-amber-500 dark:hover:bg-amber-500',
            'btn-danger': 'border-red-700 bg-red-700 text-white hover:border-red-800 hover:bg-red-800 dark:border-red-600 dark:bg-red-600 dark:hover:border-red-500 dark:hover:bg-red-500',
        };

        if (modalTitle) modalTitle.textContent = title;
        if (modalBody) modalBody.innerHTML = body;
        if (modalButton) {
            modalButton.textContent = confirmText;
            modalButton.className = `min-w-[120px] rounded-none border px-3 py-1.5 text-xs font-semibold transition-colors ${confirmStyles[confirmClass] || 'border-zinc-700 bg-zinc-700 text-white hover:border-zinc-800 hover:bg-zinc-800 dark:border-zinc-600 dark:bg-zinc-600 dark:hover:border-zinc-500 dark:hover:bg-zinc-500'}`;
            modalButton.style.minWidth = '120px';
        }

        this.pendingAction = onConfirm;
        if (window.showScheduleModal) {
            window.showScheduleModal(modalEl.id);
        } else if (window.bootstrap) {
            bootstrap.Modal.getOrCreateInstance(modalEl).show();
        }
    }

    /**
     * Submit create override form
     */
    async submitCreateOverride() {
        const form = document.getElementById('overrideForm');
        const scheduleId = form.querySelector('select[name="schedule"]')?.value;
        const overrideId = form.querySelector('input[name="override_id"]')?.value;

        if (!scheduleId) {
            this.showError('Please select a schedule');
            return;
        }

        const formData = new FormData(form);
        
        const overrideData = {
            original_user: formData.get('original_user') || null,
            replacement_user: formData.get('replacement_user'),
            start_date: formData.get('start_date'),
            end_date: formData.get('end_date'),
            reason: formData.get('reason') || '',
            is_active: true,
        };

        // Client-side validation: start <= end
        try {
            const s = new Date(overrideData.start_date);
            const e = new Date(overrideData.end_date);
            if (isNaN(s.getTime()) || isNaN(e.getTime()) || e < s) {
                this.showError('End date must be on or after start date');
                return;
            }
        } catch (e) {}

        // Include optimistic-locking timestamp when updating
        if (overrideId) {
            const updatedAt = form.querySelector('input[name="updated_at"]')?.value;
            if (updatedAt) overrideData.updated_at = updatedAt;
        }

        if (!overrideData.replacement_user || !overrideData.start_date || !overrideData.end_date) {
            this.showError('Replacement user and dates are required');
            return;
        }

        try {
            const endpoint = overrideId
                ? `${this.baseUrl}/schedules/${scheduleId}/overrides/${overrideId}/update/`
                : `${this.baseUrl}/schedules/${scheduleId}/overrides/create/`;

            const response = await fetch(endpoint, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': this.getCookie('csrftoken'),
                },
                body: JSON.stringify(overrideData),
            });

            const data = await response.json();

            if (data.success) {
                this.showSuccess(data.message);
                const modal = bootstrap.Modal.getInstance(document.getElementById('overrideModal'));
                if (modal) modal.hide();
                this.loadSchedules();
                form.reset();
                const overrideIdField = form.querySelector('input[name="override_id"]');
                if (overrideIdField) overrideIdField.value = '';
            } else {
                // Map field errors to form when available
                if (data.errors && typeof data.errors === 'object') {
                    this.displayFormErrors(form, data.errors);
                }

                // Handle optimistic lock stale response
                if (response.status === 409 || data.error === 'stale') {
                    // Offer reload-and-reopen workflow
                    const reloadAction = () => {
                        // Build URL with query params to reopen the override after reload
                        const params = new URLSearchParams();
                        if (overrideId) params.set('override_id', overrideId);
                        if (scheduleId) params.set('schedule', scheduleId);
                        const s = form.querySelector('input[name="start_date"]')?.value;
                        const e = form.querySelector('input[name="end_date"]')?.value;
                        if (s) params.set('start_date', s);
                        if (e) params.set('end_date', e);
                        const ou = form.querySelector('select[name="original_user"]')?.value;
                        const ru = form.querySelector('select[name="replacement_user"]')?.value;
                        const reason = form.querySelector('select[name="reason"]')?.value;
                        if (ou) params.set('original_user', ou);
                        if (ru) params.set('replacement_user', ru);
                        if (reason) params.set('reason', reason);
                        window.location.href = `${window.location.pathname}?${params.toString()}`;
                    };

                    this.showActionConfirmation({
                        title: 'Record Changed',
                        body: data.message || 'This override has changed since you opened it. Reload the page and reopen the editor?',
                        confirmText: 'Reload & Reopen',
                        confirmClass: 'btn-primary',
                        onConfirm: reloadAction,
                    });
                    return;
                }

                let errMsg = data.error || (overrideId ? 'Failed to update override' : 'Failed to create override');
                this.showError(errMsg);
            }
        } catch (error) {
            console.error('Error creating override:', error);
            this.showError(overrideId ? 'Failed to update override' : 'Failed to create override');
        }
    }

    /**
     * Resolve and display which scheduled user(s) are covered by the selected override date range.
     */
    async refreshOverrideCoverage() {
        const form = document.getElementById('overrideForm');
        if (!form) return;

        const scheduleId = form.querySelector('select[name="schedule"]')?.value;
        const startDate = form.querySelector('input[name="start_date"]')?.value;
        const endDate = form.querySelector('input[name="end_date"]')?.value;
        const originalUserSelect = form.querySelector('select[name="original_user"]');
        const hint = document.getElementById('overrideCoverageHint');

        if (!scheduleId || !startDate || !endDate) {
            if (hint) hint.textContent = 'Select a schedule and date range to identify covered user(s).';
            if (originalUserSelect) originalUserSelect.value = '';
            return;
        }

        try {
            const response = await fetch(`${this.baseUrl}/schedules/${scheduleId}/overrides/preview/?start_date=${startDate}&end_date=${endDate}`, {
                headers: {
                    'Accept': 'application/json',
                    'X-CSRFToken': this.getCookie('csrftoken'),
                },
                credentials: 'same-origin',
            });

            const data = await response.json();
            if (!data.success) {
                if (hint) hint.textContent = data.error || 'Unable to resolve covered user(s).';
                return;
            }

            const userNames = (data.users || []).map((user) => user.user_name);
            if (userNames.length === 0) {
                if (hint) hint.textContent = 'No scheduled user found for the selected dates.';
                if (originalUserSelect) originalUserSelect.value = '';
                return;
            }

            if (hint) {
                if (data.multiple_users) {
                    const parts = (data.users || []).map(u => `${u.user_name} (${u.covered_days}d)`);
                    hint.textContent = `Dates cover multiple users: ${parts.join(', ')}.`;
                } else {
                    hint.textContent = `Dates cover: ${userNames[0]}.`;
                }
            }

            // Populate the Original User select with the resolved covered users
            if (originalUserSelect) {
                originalUserSelect.innerHTML = (data.users || []).map(user => {
                    const uid = user.user_id || user.userId || user.id;
                    const label = user.user_name || user.user_name_display || user.name || uid;
                    const days = user.covered_days ? ` (${user.covered_days}d)` : '';
                    return `<option value="${uid}">${label}${days}</option>`;
                }).join('');

                // If a single user was covered, pre-select them.
                if (!data.multiple_users && data.users[0]) {
                    originalUserSelect.value = data.users[0].user_id || data.users[0].userId || data.users[0].id;
                } else if (data.primary_user) {
                    // Preselect the primary user (covers most days) to reduce confusion
                    originalUserSelect.value = data.primary_user;
                    // If primary_user is not in the list for some reason, leave blank
                    if (!originalUserSelect.value) originalUserSelect.value = '';
                } else {
                    // Insert a placeholder option when multiple users are present
                    const placeholder = document.createElement('option');
                    placeholder.value = '';
                    placeholder.textContent = 'Select user...';
                    placeholder.selected = true;
                    originalUserSelect.insertBefore(placeholder, originalUserSelect.firstChild);
                }
            }
        } catch (error) {
            console.error('[ScheduleManager] Error resolving override coverage:', error);
            if (hint) hint.textContent = 'Unable to resolve covered user(s).';
        }
    }

    /**
     * Submit swap request form.
     */
    async submitSwapRequest() {
        const form = document.getElementById('swapForm');
        if (!form) return;

        const formData = new FormData(form);
        const payload = {
            member_a: formData.get('member_a'),
            member_b: formData.get('member_b'),
            swap_date: formData.get('swap_date'),
            duration_days: parseInt(formData.get('duration_days') || 0),
            requires_approval: formData.has('requires_approval'),
        };

        if (!payload.member_a || !payload.member_b) {
            this.showError('Please select both User A and User B.');
            return;
        }

        if (payload.member_a === payload.member_b) {
            this.showError('User A and User B must be different.');
            return;
        }

        if (!payload.swap_date) {
            this.showError('Swap date is required.');
            return;
        }

        if (!payload.duration_days || payload.duration_days < 1) {
            this.showError('Duration must be at least 1 day.');
            return;
        }

        try {
            const response = await fetch(`${this.baseUrl}/swaps/request/`, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': this.getCookie('csrftoken'),
                },
                body: JSON.stringify(payload),
            });

            const data = await response.json();
            if (data.success) {
                this.showSuccess(data.message || 'Swap request submitted successfully.');
                const modal = bootstrap.Modal.getInstance(document.getElementById('swapModal'));
                if (modal) modal.hide();
                form.reset();
                this.loadSchedules();
                this.loadActivities();
            } else {
                this.showError(data.error || 'Failed to submit swap request.');
            }
        } catch (error) {
            console.error('[ScheduleManager] Error submitting swap request:', error);
            this.showError('Failed to submit swap request.');
        }
    }

    /**
     * Load schedule data for editing
     */
    async loadScheduleForEdit(scheduleId) {
        try {
            const response = await fetch(`${this.baseUrl}/schedules/${scheduleId}/`);
            const data = await response.json();

            if (data.success) {
                if (data.schedule?.is_edit_locked) {
                    this.showError('This schedule has ended and can no longer be edited.');
                    return;
                }
                this.currentSchedule = data.schedule;
                this.populateEditForm(data.schedule);
            } else {
                this.showError('Failed to load schedule');
            }
        } catch (error) {
            console.error('Error loading schedule:', error);
            this.showError('Failed to load schedule');
        }
    }

    /**
     * Populate edit form with schedule data
     */
    populateEditForm(schedule) {
        const form = document.querySelector('#createScheduleModal form');
        if (!form) return;

        form.querySelector('input[name="name"]').value = schedule.name;
        form.querySelector('textarea[name="description"]').value = schedule.description;
        form.querySelector('input[name="start_date"]').value = schedule.start_date;
        form.querySelector('input[name="end_date"]').value = schedule.end_date || '';
        form.querySelector('select[name="rotation_type"]').value = schedule.rotation_type;
        form.querySelector('input[name="rotation_interval"]').value = schedule.rotation_interval || 1;
        form.querySelector('input[name="auto_rotate"]').checked = !!schedule.auto_rotate;
        form.querySelector('input[name="skip_weekends"]').checked = !!schedule.skip_weekends;
        form.querySelector('input[name="skip_holidays"]').checked = !!schedule.skip_holidays;

        const eodOfficerSelect = form.querySelector('select[name="eod_support_officer"]');
        if (eodOfficerSelect) {
            const officerId = schedule.eod_support_officer?.id || schedule.eod_support_officer_id || '';
            eodOfficerSelect.value = officerId ? String(officerId) : '';
        }

        const customDaysDiv = document.getElementById('modalCustomDays');
        if (customDaysDiv) {
            customDaysDiv.style.display = schedule.rotation_type === 'custom' ? 'block' : 'none';
        }

        // Populate members
        const memberSequence = document.getElementById('memberSequence');
        memberSequence.innerHTML = '';
        schedule.members.forEach((member, idx) => {
            const row = document.createElement('div');
            row.className = 'member-row min-w-[30rem] grid grid-cols-[2rem_minmax(14rem,1fr)_6.75rem_2.25rem] items-center gap-2 border-b border-zinc-200 pb-2 last:border-b-0 last:pb-0 dark:border-zinc-800';
            row.innerHTML = `
                <span class="member-index flex h-6 w-6 shrink-0 items-center justify-center rounded-none border border-zinc-300 bg-zinc-100 text-[11px] font-extrabold text-zinc-600 dark:border-zinc-700 dark:bg-zinc-800 dark:text-zinc-300">${idx + 1}</span>
                <select class="min-h-9 min-w-0 rounded-none border border-zinc-300 bg-white px-2.5 py-1.5 text-xs text-zinc-800 focus:border-orange-500 focus:outline-none focus:ring-1 focus:ring-orange-500/20 dark:border-zinc-700 dark:bg-zinc-800 dark:text-zinc-200" name="user[]" data-current-label="${member.user.full_name}">
                    <option value="${member.user.id}" selected>${member.user.full_name}</option>
                </select>
                <div class="flex w-full shrink-0 items-center gap-1.5">
                    <input type="number" class="min-h-9 w-full rounded-none border border-zinc-300 bg-white px-2 py-1 text-center text-xs text-zinc-800 focus:border-orange-500 focus:outline-none focus:ring-1 focus:ring-orange-500/20 dark:border-zinc-700 dark:bg-zinc-800 dark:text-zinc-200" name="duration_days[]" value="${member.duration_days}" min="1">
                    <span class="whitespace-nowrap text-[11px] text-zinc-500 dark:text-zinc-400">days</span>
                </div>
                <button class="flex h-9 w-9 shrink-0 items-center justify-center rounded-none border border-red-300 bg-red-50 text-[11px] font-semibold text-red-700 transition-colors hover:border-red-400 hover:bg-red-100 dark:border-red-900/60 dark:bg-red-950/30 dark:text-red-300 dark:hover:bg-red-950/50">×</button>
            `;
            memberSequence.appendChild(row);
        });

        this.setScheduleFormMode(true);
        this.populateMemberSelects();
        
        // Open modal
        if (window.showScheduleModal) {
            window.showScheduleModal('createScheduleModal');
        } else if (window.bootstrap) {
            new bootstrap.Modal(document.getElementById('createScheduleModal')).show();
        }
    }

    /**
     * Toggle create schedule modal labels and action text by mode.
     */
    setScheduleFormMode(isEditMode) {
        const modal = document.getElementById('createScheduleModal');
        if (!modal) return;

        const title = modal.querySelector('.modal-title');
        const subtitle = modal.querySelector('.modal-header small');
        const submitButton = modal.querySelector('button[type="submit"][form="createScheduleForm"]');

        if (title) {
            title.textContent = isEditMode ? 'Edit Schedule' : 'Create New Schedule';
        }

        if (subtitle) {
            subtitle.textContent = isEditMode
                ? 'Update rotation settings and team members'
                : 'Configure rotation pattern and assign team members';
        }

        if (submitButton) {
            submitButton.textContent = isEditMode ? 'Done' : 'Create Schedule';
        }
    }

    /**
     * Reset the schedule modal back to create mode.
     */
    resetScheduleFormToCreate() {
        const form = document.getElementById('createScheduleForm');
        if (!form) return;

        this.currentSchedule = null;
        form.reset();

        const rotationTypeInput = form.querySelector('select[name="rotation_type"]');
        if (rotationTypeInput) {
            rotationTypeInput.value = 'weekly';
        }

        const eodOfficerSelect = form.querySelector('select[name="eod_support_officer"]');
        if (eodOfficerSelect) {
            eodOfficerSelect.value = '';
        }

        const customDaysDiv = document.getElementById('modalCustomDays');
        if (customDaysDiv) {
            customDaysDiv.style.display = 'none';
        }

        const memberSequence = document.getElementById('memberSequence');
        if (memberSequence) {
            memberSequence.innerHTML = '';
            this.addMemberRow();
        }

        this.setScheduleFormMode(false);
        this.populateMemberSelects();
    }

    /**
     * Get user initials from full name
     */
    getInitials(fullName) {
        if (!fullName) return '?';
        return fullName
            .split(' ')
            .slice(0, 2)
            .map(n => n[0])
            .join('')
            .toUpperCase();
    }

    /**
     * Map rotation type to default number of days
     * Returns the exact duration based on rotation type
     */
    getRotationDefaultDays(rotationType) {
        if (!rotationType) return 7;
        rotationType = rotationType.toString().toLowerCase().trim();
        
        const durationMap = {
            'daily': 1,
            'day': 1,
            'weekly': 7,
            'week': 7,
            'biweekly': 14,
            'bi-weekly': 14,
            'fortnight': 14,
            'two_week': 14,
            'monthly': 30,
            'month': 30
        };
        
        if (rotationType === 'custom') {
            // Try to read customDaysInput or rotation_interval
            const customInput = document.getElementById('customDaysInput');
            const custom = customInput ? parseInt(customInput.value) : 0;
            if (custom && !isNaN(custom) && custom > 0) return custom;
            
            const intervalInput = document.querySelector('#createScheduleForm input[name="rotation_interval"]');
            const interval = intervalInput ? parseInt(intervalInput.value) : 0;
            return (interval && !isNaN(interval) && interval > 0) ? interval : 7;
        }
        
        return durationMap[rotationType] || 7;
    }

    /**
     * Apply default durations to all member duration inputs
     * If forceUpdate is true, update all inputs regardless of current value
     */
    applyDefaultDurations(days, forceUpdate = false) {
        if (!days || isNaN(parseInt(days)) || parseInt(days) <= 0) return;
        const inputs = document.querySelectorAll('input[name="duration_days[]"]');
        inputs.forEach(input => {
            if (forceUpdate || !input.value || parseInt(input.value) <= 0) {
                input.value = days;
            }
        });
    }
    
    /**
     * Load and render rotation sequence for the first active schedule
     */
    async loadRotationSequence() {
        const list = document.getElementById('rotationSequenceList');
        
        if (this.schedules.length === 0) {
            if (list) {
                list.innerHTML = `
                    <div class="list-group-item border-0 px-3 py-2 text-center text-secondary">
                        <small style="font-size: 0.65rem;">No active schedules</small>
                    </div>
                `;
            }
            return;
        }
        
        // Use the first schedule for rotation sequence display
        const schedule = this.schedules.find((item) => item.is_active) || this.schedules[0];
        try {
            const response = await fetch(`${this.baseUrl}/schedules/${schedule.id}/`);
            const data = await response.json();
            
            if (data.success) {
                this.renderRotationSequence(data.schedule);
            }
        } catch (error) {
            console.error('[ScheduleManager] Error loading rotation sequence:', error);
            if (list) {
                list.innerHTML = `
                    <div class="list-group-item border-0 px-3 py-2 text-center text-secondary">
                        <small style="font-size: 0.65rem;">Error loading rotation sequence</small>
                    </div>
                `;
            }
        }
    }
    
    /**
     * Calculate remaining days for current member in rotation
     */
    calculateRemainingDays(schedule) {
        if (!schedule.start_date || !schedule.members || schedule.members.length === 0) {
            return { remaining: 0, total: 0, percentage: 0 };
        }
        
        const startDate = new Date(schedule.start_date);
        const today = new Date();
        today.setHours(0, 0, 0, 0);
        startDate.setHours(0, 0, 0, 0);
        
        // Calculate days elapsed since schedule start
        const daysElapsed = Math.floor((today - startDate) / (1000 * 60 * 60 * 24));
        
        let dayCounter = 0;
        let currentMemberIndex = -1;
        
        // Find which member should be current based on elapsed days
        for (let i = 0; i < schedule.members.length; i++) {
            const memberDays = schedule.members[i].duration_days || 7;
            if (daysElapsed < dayCounter + memberDays) {
                currentMemberIndex = i;
                break;
            }
            dayCounter += memberDays;
        }
        
        // If no member found, we're past all members — compute by cycling
        if (currentMemberIndex === -1) {
            const cycleTotalDays = schedule.members.reduce((sum, m) => sum + (m.duration_days || 7), 0) || 1;
            const remainder = daysElapsed % cycleTotalDays;
            // Walk members to find the index that contains the remainder
            let acc = 0;
            for (let i = 0; i < schedule.members.length; i++) {
                const md = schedule.members[i] && (schedule.members[i].duration_days || 7);
                if (remainder < acc + md) {
                    currentMemberIndex = i;
                    dayCounter = (Math.floor(daysElapsed / cycleTotalDays)) * cycleTotalDays + acc;
                    break;
                }
                acc += md;
            }
            // Fallback to first member if something unexpected happens
            if (currentMemberIndex === -1) {
                currentMemberIndex = 0;
                dayCounter = Math.floor(daysElapsed / cycleTotalDays) * cycleTotalDays;
            }
        }
        
        const currentMember = schedule.members[currentMemberIndex];
        const totalDays = currentMember.duration_days || 7;
        const daysIntoRotation = daysElapsed - dayCounter;
        const remaining = Math.max(0, totalDays - daysIntoRotation);
        // Progress percentage: show remaining days (inverse of elapsed)
        const progressPercentage = totalDays > 0 ? Math.round((remaining / totalDays) * 100) : 0;
        
        return { remaining, total: totalDays, percentage: progressPercentage, daysIntoRotation };
    }

    /**
     * Render rotation sequence in the sidebar
     */
    renderRotationSequence(schedule) {
        const list = document.getElementById('rotationSequenceList');
        if (!list) return;
        
        if (!schedule.members || schedule.members.length === 0) {
            list.innerHTML = `
                <div class="list-group-item border-0 px-3 py-2 text-center text-secondary">
                    <small style="font-size: 0.65rem;">No members in this schedule</small>
                </div>
            `;
            return;
        }
        
        let html = '';
        
        const currentMemberId = schedule.current_member?.id;
        const nextMemberId = schedule.next_member?.id;
        const rotationData = this.calculateRemainingDays(schedule);

        // Show all members in sequence
        schedule.members.forEach((member) => {
            const isCurrent = currentMemberId && member.id === currentMemberId;
            const isNext = nextMemberId && member.id === nextMemberId;
            const badgeClass = isCurrent ? 'rotation-badge-current' : (isNext ? 'rotation-badge-next' : 'rotation-badge-upcoming');
            const badgeText = isCurrent ? 'Current' : (isNext ? 'Next' : 'Upcoming');
            const markerClass = isCurrent ? 'rotation-marker-current' : (isNext ? 'rotation-marker-next' : 'rotation-marker-upcoming');
            
            // Show remaining days for current member
            const progressBar = isCurrent ? `
                <div class="mt-2">
                    <div class="d-flex justify-content-between align-items-center mb-1" style="font-size: 0.55rem;">
                        <span class="text-secondary">${rotationData.remaining} of ${rotationData.total} days remaining</span>
                        <span class="fw-bold" style="color: var(--orange-700);">${rotationData.percentage}%</span>
                    </div>
                    <div class="progress" style="height: 4px; border-radius: 2px;">
                        <div class="progress-bar schedule-progress-bar" style="width: ${rotationData.percentage}%"></div>
                    </div>
                </div>
            ` : '';
            
            html += `
                <div class="list-group-item border-0 px-3 py-2 ${isNext ? 'bg-light' : ''}">
                    <div class="d-flex gap-2">
                        <div class="timeline-marker ${markerClass} rounded-circle mt-1" style="min-width: 8px; height: 8px;"></div>
                        <div class="grow">
                            <div class="d-flex justify-content-between align-items-start">
                                <div>
                                    <strong style="font-size: 0.75rem;">${member.user.full_name}</strong>
                                    <small class="text-secondary d-block" style="font-size: 0.6rem;">${schedule.name}</small>
                                </div>
                                <span class="badge ${badgeClass} rounded-pill" style="font-size: 0.55rem;">${badgeText}</span>
                            </div>
                            <div class="d-flex justify-content-between text-secondary mt-1" style="font-size: 0.6rem;">
                                <span>${member.duration_days || 7} days</span><span>${schedule.rotation_type}</span>
                            </div>
                            ${progressBar}
                        </div>
                    </div>
                </div>
            `;
        });
        
        list.innerHTML = html;
    }

    /**
     * Show success notification
     */
    showSuccess(message) {
        const alertDiv = document.createElement('div');
        alertDiv.className = 'fixed right-3 top-3 z-[9999] border border-emerald-300 bg-emerald-50 px-3 py-2 text-sm text-emerald-800 shadow-none dark:border-emerald-900/60 dark:bg-emerald-950/30 dark:text-emerald-300';
        alertDiv.style.zIndex = '9999';
        alertDiv.innerHTML = `
            ${message}
            <button type="button" class="ml-3 inline-flex items-center justify-center border-0 bg-transparent p-0 text-emerald-700 hover:text-emerald-900 dark:text-emerald-300 dark:hover:text-white">×</button>
        `;
        document.body.appendChild(alertDiv);
        setTimeout(() => alertDiv.remove(), 5000);
    }

    /**
     * Show error notification
     */
    showError(message) {
        const alertDiv = document.createElement('div');
        alertDiv.className = 'fixed right-3 top-3 z-[9999] border border-red-300 bg-red-50 px-3 py-2 text-sm text-red-800 shadow-none dark:border-red-900/60 dark:bg-red-950/30 dark:text-red-300';
        alertDiv.style.zIndex = '9999';
        alertDiv.innerHTML = `
            ${message}
            <button type="button" class="ml-3 inline-flex items-center justify-center border-0 bg-transparent p-0 text-red-700 hover:text-red-900 dark:text-red-300 dark:hover:text-white">×</button>
        `;
        document.body.appendChild(alertDiv);
        setTimeout(() => alertDiv.remove(), 5000);
    }

    /**
     * Load recent activities for the activity feed
     */
    async loadActivities(reset = false) {
        const container = document.getElementById('recentActivityList');
        if (!container) return;

        if (this.activityIsLoading) return;

        if (reset) {
            this.activityPage = 1;
            this.activityHasNext = true;
            container.innerHTML = `
                <div class="list-group-item border-0 px-3 py-2 text-center text-secondary">
                    <small style="font-size: 0.65rem;">Loading activity...</small>
                </div>
            `;
        }

        if (!this.activityHasNext) return;

        this.activityIsLoading = true;

        try {
            const response = await fetch(`${this.baseUrl}/activity/?page=${this.activityPage}&page_size=${this.activityPageSize}`, {
                credentials: 'same-origin',
                headers: { 'Accept': 'application/json' },
            });
            const data = await response.json();

            const activities = Array.isArray(data.activities) ? data.activities : [];
            if (data.success && activities.length > 0) {
                this.renderActivities(activities, { append: this.activityPage > 1 });
                this.activityHasNext = !!(data.pagination && data.pagination.has_next);
                this.activityPage += 1;

                if (this.activityHasNext) {
                    this.renderActivityFooter(container, 'Scroll to load more activity...');
                }

                this.maybeAutoFillActivityContainer(container);
            } else {
                if (this.activityPage === 1) {
                    container.innerHTML = `
                        <div class="list-group-item border-0 px-3 py-2 text-center text-secondary">
                            <small style="font-size: 0.65rem;">No recent activity</small>
                        </div>
                    `;
                }
                this.activityHasNext = false;
            }
        } catch (error) {
            console.error('[ScheduleManager] Error loading activities:', error);
            if (this.activityPage === 1) {
                container.innerHTML = `
                    <div class="list-group-item border-0 px-3 py-2 text-center text-secondary">
                        <small style="font-size: 0.65rem;">Unable to load activity</small>
                    </div>
                `;
            }
            this.activityHasNext = false;
        } finally {
            this.activityIsLoading = false;
        }
    }
    
    /**
     * Render activities in the Recent Activity section
     */
    renderActivities(activities, options = {}) {
        const container = document.getElementById('recentActivityList');
        if (!container) return;

        const append = !!options.append;

        const oldFooter = container.querySelector('.recent-activity-footer');
        if (oldFooter) oldFooter.remove();
        
        const iconMap = {
            'schedule_created': { symbol: '+', color: '#137333' },
            'schedule_updated': { symbol: '✎', color: '#1A73E8' },
            'schedule_deleted': { symbol: '🗑', color: '#C5221F' },
            'schedule_rotated': { symbol: '↻', color: '#C2410C' },
            'member_added': { symbol: '＋', color: '#137333' },
            'member_removed': { symbol: '−', color: '#5F6368' },
            'override_created': { symbol: '✓', color: '#A07500' },
            'override_ended': { symbol: '×', color: '#5F6368' },
            'swap_approved': { symbol: '⇄', color: '#1A73E8' },
            'swap_requested': { symbol: '⇄', color: '#5F6368' },
            'schedule_paused': { symbol: '⏸', color: '#A07500' },
            'schedule_resumed': { symbol: '▶', color: '#137333' },
        };
        
        let html = '';
        activities.forEach(activity => {
            const typeInfo = iconMap[activity.activity_type] || { symbol: '•', color: '#5F6368' };
            const rgb = this.hexToRgb(typeInfo.color);
            
            html += `
                <div style="
                    padding: 6px 8px;
                    border-bottom: 1px solid #E8EAED;
                    display: flex;
                    gap: 6px;
                    align-items: flex-start;
                    font-size: 0.6875rem;
                " data-activity-item="1">
                    <div style="
                        width: 24px;
                        height: 24px;
                        border-radius: 50%;
                        display: flex;
                        align-items: center;
                        justify-content: center;
                        flex-shrink: 0;
                        background-color: rgba(${rgb}, 0.12);
                        margin-top: 2px;
                    ">
                        <span style="
                            color: ${typeInfo.color};
                            font-weight: 700;
                            font-size: 0.65rem;
                            line-height: 1;
                        ">${typeInfo.symbol}</span>
                    </div>
                    <div style="flex-grow: 1; min-width: 0;">
                        <div style="display: flex; justify-content: space-between; align-items: flex-start; gap: 6px; margin-bottom: 2px;">
                            <strong style="
                                font-size: 0.68rem;
                                color: #202124;
                                line-height: 1.3;
                                word-break: break-word;
                            ">${this.esc(activity.title)}</strong>
                            <span style="
                                color: #80868B;
                                font-size: 0.6rem;
                                flex-shrink: 0;
                                white-space: nowrap;
                                margin-left: 4px;
                            ">${this.esc(activity.created_at_relative)}</span>
                        </div>
                        <div style="
                            color: #5F6368;
                            font-size: 0.6rem;
                            line-height: 1.35;
                            word-break: break-word;
                            margin-bottom: 2px;
                        ">${this.esc(activity.description)}</div>
                        <div style="
                            color: #80868B;
                            font-size: 0.58rem;
                            line-height: 1.2;
                        ">By ${this.esc(activity.user?.full_name || 'System')}</div>
                    </div>
                </div>
            `;
        });

        if (append) {
            container.insertAdjacentHTML('beforeend', html);
        } else {
            container.innerHTML = html;
        }
    }

    /**
     * Helper: Convert hex color to RGB tuple for rgba
     */
    hexToRgb(hex) {
        const result = /^#?([a-f\d]{2})([a-f\d]{2})([a-f\d]{2})$/i.exec(hex);
        return result ? `${parseInt(result[1], 16)}, ${parseInt(result[2], 16)}, ${parseInt(result[3], 16)}` : '0, 0, 0';
    }

    /**
     * Helper: HTML escape (used in activity rendering)
     */
    esc(v) {
        return String(v || '').replace(/[&<>"']/g, ch => ({
            '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
        }[ch] || ch));
    }
    
    /**
     * Load calendar events from the backend
     */
    async loadCalendarEvents(calendarInstance) {
        if (!calendarInstance) return;
        
        try {
            const view = calendarInstance.view;
            const start = view.currentStart.toISOString();
            const end = view.currentEnd.toISOString();
            
            const response = await fetch(`${this.baseUrl}/calendar-events/?start=${start}&end=${end}&include_holidays=true`);
            const data = await response.json();
            
            if (data.success) {
                const events = (data.events || []).map((event) => {
                    if (event?.extendedProps?.type === 'Holiday') {
                        event.classNames = event.classNames || [];
                        if (!event.classNames.includes('fc-event-holiday')) {
                            event.classNames.push('fc-event-holiday');
                        }
                        if (event.display === 'background') {
                            delete event.display;
                        }
                    }
                    return event;
                });

                // Remove old events and add new ones
                calendarInstance.removeAllEvents();
                calendarInstance.addEventSource(events);
            }
        } catch (error) {
            console.error('[ScheduleManager] Error loading calendar events:', error);
        }
    }

    /**
     * Update the stats row with schedule data
     */
    updateStats() {
        // Ensure stat cards are marked loaded and skeletons hidden
        document.querySelectorAll('.stat-card').forEach(function(card) {
            card.classList.remove('is-loading','is-error');
            card.classList.add('is-loaded');
        });

        const SKEL_IDS = ['skel_currentMemberName','skel_currentMemberStatus','skel_currentMemberCount',
                           'skel_nextMemberName','skel_nextMemberStatus','skel_nextMemberCount',
                           'skel_cycleProgressPercent','skel_cycleProgressLabel'];
        const STAT_ELS = ['currentMemberName','currentMemberStatus','currentMemberCount',
                          'nextMemberName','nextMemberStatus','nextMemberCount',
                          'cycleProgressPercent','cycleProgressLabel','activeCount','overrideCount'];
        
        SKEL_IDS.forEach(id => {
            const el = document.getElementById(id);
            if (el) el.style.display = 'none';
        });
        STAT_ELS.forEach(id => {
            const el = document.getElementById(id);
            if (el) el.classList.remove('hidden');
        });
        
        if (this.schedules.length === 0) {
            document.getElementById('currentMemberName').textContent = '—';
            document.getElementById('currentMemberStatus').textContent = 'No active schedules';
            document.getElementById('currentMemberCount').textContent = '0';
            document.getElementById('nextMemberName').textContent = '—';
            document.getElementById('nextMemberStatus').textContent = 'No upcoming';
            document.getElementById('nextMemberCount').textContent = '0';
            document.getElementById('cycleProgressPercent').textContent = '—';
            document.getElementById('cycleProgressLabel').textContent = 'No active schedule';
            document.getElementById('cycleProgressBar').style.width = '0%';
            document.getElementById('cycleStart').textContent = '—';
            document.getElementById('cycleEnd').textContent = '—';
            document.getElementById('activeCount').textContent = '0';
            document.getElementById('overrideCount').textContent = '0';
            this.loadOverrideCount();
            return;
        }

        // Count active schedules
        const activeSchedules = this.schedules.filter(s => s.is_active);
        const pausedSchedules = this.schedules.filter(s => !s.is_active);
        
        // Load override count from API
        this.loadOverrideCount();
        
        // Get first active schedule's current member
        const firstActive = activeSchedules.find(s => s.current_member);
        if (firstActive && firstActive.current_member) {
            document.getElementById('currentMemberName').textContent = firstActive.current_member.user.full_name;
            document.getElementById('currentMemberStatus').textContent = firstActive.name;
            document.getElementById('currentMemberCount').textContent = activeSchedules.length;
        } else {
            document.getElementById('currentMemberName').textContent = '—';
            document.getElementById('currentMemberStatus').textContent = 'No one on duty';
            document.getElementById('currentMemberCount').textContent = activeSchedules.length;
        }

        // Get next member
        if (firstActive && firstActive.next_member) {
            document.getElementById('nextMemberName').textContent = firstActive.next_member.user.full_name;
            document.getElementById('nextMemberStatus').textContent = `Rotates ${new Date(firstActive.next_rotation_date).toLocaleDateString()}`;
            document.getElementById('nextMemberCount').textContent = activeSchedules.length;
        } else {
            document.getElementById('nextMemberName').textContent = '—';
            document.getElementById('nextMemberStatus').textContent = 'No upcoming rotation';
            document.getElementById('nextMemberCount').textContent = activeSchedules.length;
        }

        // Cycle progress based on the overall schedule window (start_date to end_date).
        if (firstActive) {
            const startDate = new Date(`${firstActive.start_date}T00:00:00`);
            // Use end_date for overall schedule progress, not next_rotation_date
            const endDate = firstActive.end_date 
                ? new Date(`${firstActive.end_date}T00:00:00`)
                : null;
            const now = new Date();

            let progressPercent = 0;
            if (startDate && endDate && endDate > startDate) {
                const totalMs = endDate.getTime() - startDate.getTime();
                const elapsedMs = Math.min(Math.max(now.getTime() - startDate.getTime(), 0), totalMs);
                progressPercent = Math.round((elapsedMs / totalMs) * 100);
            }

            document.getElementById('cycleProgressPercent').textContent = `${progressPercent}%`;
            document.getElementById('cycleProgressLabel').textContent = 'Overall Schedule';
            document.getElementById('cycleProgressBar').style.width = `${progressPercent}%`;
            document.getElementById('cycleStart').textContent = `Started ${startDate.toLocaleDateString('en-GB')}`;
            document.getElementById('cycleEnd').textContent = endDate ? `Ends ${endDate.toLocaleDateString('en-GB')}` : '—';
        }

        // System status
        document.getElementById('activeCount').textContent = this.schedules.length;
    }
    
    /**
     * Load active override count from API
     */
    async loadOverrideCount() {
        try {
            const response = await fetch(`${this.baseUrl}/schedule-overrides/active/`, {
                credentials: 'same-origin',
                headers: { 'Accept': 'application/json' }
            });

            if (!response.ok) {
                throw new Error(`HTTP ${response.status}: ${response.statusText}`);
            }

            const data = await response.json();
            
            if (data.success) {
                document.getElementById('overrideCount').textContent = data.count ?? '0';
            } else {
                throw new Error(data.error || 'Failed to load override count');
            }
        } catch (error) {
            console.error('[ScheduleManager] Error loading override count:', error);
            document.getElementById('overrideCount').textContent = '0';
        }
    }

    /**
     * Get CSRF token from cookies
     */
    getCookie(name) {
        let cookieValue = null;
        if (document.cookie && document.cookie !== '') {
            const cookies = document.cookie.split(';');
            for (let i = 0; i < cookies.length; i++) {
                const cookie = cookies[i].trim();
                if (cookie.substring(0, name.length + 1) === (name + '=')) {
                    cookieValue = decodeURIComponent(cookie.substring(name.length + 1));
                    break;
                }
            }
        }
        return cookieValue;
    }
}

// Initialize Schedule Manager when DOM is loaded
document.addEventListener('DOMContentLoaded', () => {
    window.scheduleManager = new ScheduleManager();
});
