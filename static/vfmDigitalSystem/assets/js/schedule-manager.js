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
        this.init();
    }

    init() {
        console.log('[ScheduleManager] Initializing...');
        this.setupEventListeners();
        this.loadSchedules();
        this.loadUsers();
        // Ensure modal event listener is set up after a short delay for DOM readiness
        setTimeout(() => this.setupModalListener(), 100);
    }

    setupModalListener() {
        const createModal = document.getElementById('createScheduleModal');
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
        console.log('[ScheduleManager] Modal listener set up');
    }

    setupEventListeners() {
        // Create Schedule Modal - Rotation Type Change Handler
        const modalRotationType = document.getElementById('modalRotationType');
        if (modalRotationType) {
            modalRotationType.addEventListener('change', (e) => {
                const customDaysDiv = document.getElementById('modalCustomDays');
                const rotationType = e.target.value;
                
                console.log('[ScheduleManager] Rotation type changed to:', rotationType);
                
                // Show/hide custom days input
                if (rotationType === 'custom') {
                    if (customDaysDiv) customDaysDiv.style.display = 'block';
                } else {
                    if (customDaysDiv) customDaysDiv.style.display = 'none';
                }
                
                // Apply default durations to all member rows based on rotation type
                try {
                    const defaultDays = this.getRotationDefaultDays(rotationType);
                    console.log('[ScheduleManager] Applying default days:', defaultDays, 'for type:', rotationType);
                    // Force update all duration inputs when rotation type changes
                    this.applyDefaultDurations(defaultDays, true);
                } catch (err) {
                    console.error('[ScheduleManager] Error applying default durations:', err);
                }
            });
        }
        
        // Set initial duration when custom days input changes
        const customDaysInput = document.getElementById('customDaysInput');
        if (customDaysInput) {
            customDaysInput.addEventListener('input', (e) => {
                const days = parseInt(e.target.value) || 7;
                console.log('[ScheduleManager] Custom days changed to:', days);
                // Force update all duration inputs when custom days changes
                this.applyDefaultDurations(days, true);
            });
        }

        // Add Member button
        const addMemberBtn = document.getElementById('addMember');
        if (addMemberBtn) {
            addMemberBtn.addEventListener('click', (e) => {
                e.preventDefault();
                this.addMemberRow();
            });
        }

        // Remove member buttons (delegated)
        document.addEventListener('click', (e) => {
            if (e.target.classList.contains('remove-member')) {
                e.preventDefault();
                e.target.closest('.member-row').remove();
                this.updateMemberNumbers();
            }
        });

        // Create Schedule form submission
        const createScheduleForm = document.getElementById('createScheduleForm');
        if (createScheduleForm) {
            createScheduleForm.addEventListener('submit', (e) => {
                e.preventDefault();
                this.submitCreateSchedule();
            });
        }

        // Override form submission
        const overrideForm = document.getElementById('overrideForm');
        if (overrideForm) {
            overrideForm.addEventListener('submit', (e) => {
                e.preventDefault();
                this.submitCreateOverride();
            });
        }

        // Swap form submission
        const swapForm = document.getElementById('swapForm');
        if (swapForm) {
            swapForm.addEventListener('submit', (e) => {
                e.preventDefault();
                this.submitSwapRequest();
            });
        }

        // Edit schedule buttons
        document.addEventListener('click', (e) => {
            if (e.target.closest('[data-action="edit-schedule"]')) {
                const scheduleId = e.target.closest('[data-schedule-id]')?.dataset.scheduleId;
                if (scheduleId) this.loadScheduleForEdit(scheduleId);
            }
        });
    }

    /**
     * Load all active schedules
     */
    async loadSchedules() {
        try {
            console.log('[ScheduleManager] Loading schedules...');
            const response = await fetch(`${this.baseUrl}/schedules/`);
            const data = await response.json();

            if (data.success) {
                this.schedules = data.schedules;
                this.renderSchedulesTable();
                this.populateScheduleSelects();
                this.loadRotationSequence();
                this.updateStats();
                // Notify other UI components (e.g. FullCalendar) to refresh their data.
                document.dispatchEvent(new CustomEvent('schedule-data-changed'));
                console.log('[ScheduleManager] Schedules loaded:', this.schedules.length);
            } else {
                console.warn('[ScheduleManager] Failed to load schedules:', data.error);
            }
        } catch (error) {
            console.error('[ScheduleManager] Error loading schedules:', error);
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
        const tbody = document.getElementById('schedulesTableBody');
        if (!tbody) return;

        if (this.schedules.length === 0) {
            tbody.innerHTML = `
                <tr>
                    <td colspan="7" class="text-center py-3 text-secondary">
                        <i class="ti ti-inbox"></i> No active schedules yet
                    </td>
                </tr>
            `;
            return;
        }

        tbody.innerHTML = this.schedules.map(schedule => `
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
                    <span class="d-flex align-items-center gap-1" style="font-size: 0.65rem;">
                        <span class="live-dot-sm bg-success rounded-circle"></span>
                        ${schedule.is_active ? 'Active' : 'Inactive'}
                    </span>
                </td>
                <td class="text-end pe-3">
                    <div class="btn-group btn-group-sm">
                        <button class="btn btn-outline-secondary btn-sm py-0 px-1" title="Edit" data-action="edit-schedule">
                            <i class="ti ti-edit" style="font-size: 0.7rem;"></i>
                        </button>
                        <button class="btn btn-outline-secondary btn-sm py-0 px-1" title="Pause" data-action="pause-schedule">
                            <i class="ti ti-player-pause" style="font-size: 0.7rem;"></i>
                        </button>
                        <button class="btn btn-outline-secondary btn-sm py-0 px-1" title="History" data-action="history-schedule">
                            <i class="ti ti-history" style="font-size: 0.7rem;"></i>
                        </button>
                    </div>
                </td>
            </tr>
        `).join('');
    }

    /**
     * Populate schedule selector dropdowns in modals
     */
    populateScheduleSelects() {
        const selects = document.querySelectorAll('select[name="schedule"], select.schedule-select');
        selects.forEach(select => {
            const currentValue = select.value;
            select.innerHTML = this.schedules.map(s => `
                <option value="${s.id}">${s.name} (${s.current_member?.user?.full_name || 'Unassigned'})</option>
            `).join('');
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
        row.className = 'd-flex align-items-center gap-1 mb-1 member-row';
        
        // Get current rotation type to set default duration
        let rotationType = 'weekly';
        const rotationTypeSelect = document.querySelector('#createScheduleForm select[name="rotation_type"]');
        if (rotationTypeSelect && rotationTypeSelect.value) {
            rotationType = rotationTypeSelect.value;
        }
        const defaultDays = this.getRotationDefaultDays(rotationType);
        
        row.innerHTML = `
            <span class="badge bg-secondary rounded-pill" style="font-size: 0.55rem;">${count}</span>
            <select class="form-select form-select-sm small flex-grow-1" name="user[]">
                <option value="">Select team member...</option>
            </select>
            <input type="number" class="form-control form-control-sm small" name="duration_days[]" value="${defaultDays}" style="width: 55px;" min="1">
            <span class="text-secondary" style="font-size: 0.6rem;">d</span>
            <button class="btn btn-sm btn-outline-danger py-0 px-1 remove-member" style="font-size: 0.6rem;">×</button>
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
            const badge = row.querySelector('.badge');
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
        // Update member selects (clear and repopulate)
        const memberSelects = document.querySelectorAll('select[name="user[]"]');
        memberSelects.forEach(select => {
            const currentValue = select.value;
            select.innerHTML = '<option value="">Select team member...</option>';
            
            if (users.length === 0) {
                const noOpt = document.createElement('option');
                noOpt.value = '';
                noOpt.textContent = 'No authorized users';
                noOpt.disabled = true;
                select.appendChild(noOpt);
            } else {
                users.forEach(user => {
                    const option = document.createElement('option');
                    option.value = user.id;
                    option.textContent = `${user.first_name} ${user.last_name}`;
                    if (user.email) {
                        option.textContent += ` (${user.email})`;
                    }
                    select.appendChild(option);
                });
            }
            
            // Restore value if still valid
            if (currentValue && users.some(u => u.id === currentValue)) {
                select.value = currentValue;
            }
        });

        // Update override user selects (clear and repopulate)
        const overrideSelects = document.querySelectorAll('#overrideModal select[name*="user"]');
        overrideSelects.forEach(select => {
            const currentValue = select.value;
            select.innerHTML = '<option value="">Select user...</option>';
            
            users.forEach(user => {
                const option = document.createElement('option');
                option.value = user.id;
                option.textContent = `${user.first_name} ${user.last_name}`;
                if (user.email) {
                    option.textContent += ` (${user.email})`;
                }
                select.appendChild(option);
            });
            
            // Restore value if still valid
            if (currentValue && users.some(u => u.id === currentValue)) {
                select.value = currentValue;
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
            const response = await fetch(`${this.baseUrl}/schedules/create/`, {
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
                this.showSuccess(data.message);
                // Close modal
                const modal = bootstrap.Modal.getInstance(document.getElementById('createScheduleModal'));
                if (modal) modal.hide();
                // Reload schedules
                this.loadSchedules();
                // Reset form
                form.reset();
            } else {
                console.error('[ScheduleManager] Schedule creation failed:', data.error);
                this.showError(data.error || 'Failed to create schedule');
            }
        } catch (error) {
            console.error('Error creating schedule:', error);
            this.showError('Failed to create schedule');
        }
    }

    /**
     * Submit create override form
     */
    async submitCreateOverride() {
        const form = document.getElementById('overrideForm');
        const scheduleId = form.querySelector('select[name="schedule"]')?.value;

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

        if (!overrideData.replacement_user || !overrideData.start_date || !overrideData.end_date) {
            this.showError('Replacement user and dates are required');
            return;
        }

        try {
            const response = await fetch(`${this.baseUrl}/schedules/${scheduleId}/overrides/create/`, {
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
            } else {
                this.showError(data.error || 'Failed to create override');
            }
        } catch (error) {
            console.error('Error creating override:', error);
            this.showError('Failed to create override');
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

        // Populate members
        const memberSequence = document.getElementById('memberSequence');
        memberSequence.innerHTML = '';
        schedule.members.forEach((member, idx) => {
            const row = document.createElement('div');
            row.className = 'd-flex align-items-center gap-1 mb-1 member-row';
            row.innerHTML = `
                <span class="badge bg-secondary rounded-pill" style="font-size: 0.55rem;">${idx + 1}</span>
                <select class="form-select form-select-sm small flex-grow-1" name="user[]">
                    <option value="${member.user.id}">${member.user.full_name}</option>
                </select>
                <input type="number" class="form-control form-control-sm small" name="duration_days[]" value="${member.duration_days}" style="width: 55px;" min="1">
                <span class="text-secondary" style="font-size: 0.6rem;">d</span>
                <button class="btn btn-sm btn-outline-danger py-0 px-1 remove-member" style="font-size: 0.6rem;">×</button>
            `;
            memberSequence.appendChild(row);
        });
        
        // Open modal
        const modal = new bootstrap.Modal(document.getElementById('createScheduleModal'));
        modal.show();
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
        const schedule = this.schedules[0];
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
        
        // Show all members in sequence
        schedule.members.forEach((member, idx) => {
            const isCurrent = member.order === 1;
            const isNext = member.order === 2;
            const badgeClass = isCurrent ? 'bg-primary' : (isNext ? 'bg-success' : 'bg-info');
            const badgeText = isCurrent ? 'Current' : (isNext ? 'Next' : 'Upcoming');
            const markerClass = isCurrent ? 'bg-primary' : (isNext ? 'bg-success' : 'bg-info');
            
            html += `
                <div class="list-group-item border-0 px-3 py-2 ${isNext ? 'bg-success bg-opacity-10' : ''}">
                    <div class="d-flex gap-2">
                        <div class="timeline-marker ${markerClass} rounded-circle mt-1" style="min-width: 8px; height: 8px;"></div>
                        <div class="flex-grow-1">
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
                            ${isCurrent ? '<div class="progress mt-1" style="height: 3px;"><div class="progress-bar bg-primary" style="width: 60%"></div></div>' : ''}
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
        alertDiv.className = 'alert alert-success alert-dismissible fade show position-fixed top-0 end-0 m-3';
        alertDiv.style.zIndex = '9999';
        alertDiv.innerHTML = `
            ${message}
            <button type="button" class="btn-close" data-bs-dismiss="alert"></button>
        `;
        document.body.appendChild(alertDiv);
        setTimeout(() => alertDiv.remove(), 5000);
    }

    /**
     * Show error notification
     */
    showError(message) {
        const alertDiv = document.createElement('div');
        alertDiv.className = 'alert alert-danger alert-dismissible fade show position-fixed top-0 end-0 m-3';
        alertDiv.style.zIndex = '9999';
        alertDiv.innerHTML = `
            ${message}
            <button type="button" class="btn-close" data-bs-dismiss="alert"></button>
        `;
        document.body.appendChild(alertDiv);
        setTimeout(() => alertDiv.remove(), 5000);
    }

    /**
     * Load recent activities for the activity feed
     */
    async loadActivities() {
        const container = document.getElementById('recentActivityList');
        if (!container) return;
        
        try {
            const response = await fetch(`${this.baseUrl}/activity/?limit=10`);
            const data = await response.json();
            
            if (data.success && data.activities.length > 0) {
                this.renderActivities(data.activities);
            } else {
                container.innerHTML = `
                    <div class="list-group-item border-0 px-3 py-2 text-center text-secondary">
                        <small style="font-size: 0.65rem;">No recent activity</small>
                    </div>
                `;
            }
        } catch (error) {
            console.error('[ScheduleManager] Error loading activities:', error);
            container.innerHTML = `
                <div class="list-group-item border-0 px-3 py-2 text-center text-secondary">
                    <small style="font-size: 0.65rem;">Unable to load activity</small>
                </div>
            `;
        }
    }
    
    /**
     * Render activities in the Recent Activity section
     */
    renderActivities(activities) {
        const container = document.getElementById('recentActivityList');
        if (!container) return;
        
        const iconMap = {
            'schedule_created': { icon: 'ti-plus', color: 'primary' },
            'schedule_updated': { icon: 'ti-edit', color: 'info' },
            'schedule_deleted': { icon: 'ti-trash', color: 'danger' },
            'schedule_rotated': { icon: 'ti-rotate', color: 'primary' },
            'member_added': { icon: 'ti-user-plus', color: 'success' },
            'member_removed': { icon: 'ti-user-minus', color: 'secondary' },
            'override_created': { icon: 'ti-user-check', color: 'warning' },
            'override_ended': { icon: 'ti-user-x', color: 'secondary' },
            'swap_approved': { icon: 'ti-arrows-exchange', color: 'info' },
            'swap_requested': { icon: 'ti-arrows-exchange', color: 'secondary' },
            'schedule_paused': { icon: 'ti-player-pause', color: 'warning' },
            'schedule_resumed': { icon: 'ti-player-play', color: 'success' },
        };
        
        let html = '';
        activities.forEach(activity => {
            const typeInfo = iconMap[activity.activity_type] || { icon: 'ti-activity', color: 'secondary' };
            const bgColor = `bg-${typeInfo.color} bg-opacity-10`;
            
            html += `
                <div class="list-group-item border-0 px-3 py-2">
                    <div class="d-flex gap-2">
                        <div class="${bgColor} rounded-circle d-flex align-items-center justify-content-center" style="width: 28px; height: 28px;">
                            <i class="ti ti-${typeInfo.icon} text-${typeInfo.color}" style="font-size: 0.7rem;"></i>
                        </div>
                        <div class="flex-grow-1">
                            <div class="d-flex justify-content-between">
                                <strong style="font-size: 0.7rem;">${activity.title}</strong>
                                <small class="text-secondary" style="font-size: 0.6rem;">${activity.created_at_relative}</small>
                            </div>
                            <small class="text-secondary" style="font-size: 0.6rem;">${activity.description}</small>
                        </div>
                    </div>
                </div>
            `;
        });
        
        container.innerHTML = html;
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
                // Remove old events and add new ones
                calendarInstance.removeAllEvents();
                calendarInstance.addEventSource(data.events);
            }
        } catch (error) {
            console.error('[ScheduleManager] Error loading calendar events:', error);
        }
    }

    /**
     * Update the stats row with schedule data
     */
    updateStats() {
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
            return;
        }

        // Count active schedules
        const activeSchedules = this.schedules.filter(s => s.is_active);
        const pausedSchedules = this.schedules.filter(s => !s.is_active);
        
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

        // Cycle progress (simplified - show 50% if active)
        if (firstActive) {
            document.getElementById('cycleProgressPercent').textContent = '50%';
            document.getElementById('cycleProgressLabel').textContent = firstActive.rotation_type;
            document.getElementById('cycleProgressBar').style.width = '50%';
            document.getElementById('cycleStart').textContent = `Started ${new Date(firstActive.start_date || Date.now()).toLocaleDateString()}`;
            document.getElementById('cycleEnd').textContent = firstActive.next_rotation_date ? `Ends ${new Date(firstActive.next_rotation_date).toLocaleDateString()}` : '—';
        }

        // System status
        document.getElementById('activeCount').textContent = activeSchedules.length;
        document.getElementById('overrideCount').textContent = '0'; // Would need override count from API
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
