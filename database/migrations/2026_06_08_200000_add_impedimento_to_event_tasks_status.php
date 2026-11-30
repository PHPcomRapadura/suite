<?php

use Illuminate\Database\Migrations\Migration;
use Illuminate\Support\Facades\DB;

return new class extends Migration
{
    public function up(): void
    {
        $driver = DB::getDriverName();

        if (in_array($driver, ['mysql', 'mariadb'], true)) {
            DB::statement("ALTER TABLE event_tasks MODIFY COLUMN status ENUM('a_fazer', 'em_andamento', 'em_revisao', 'impedimento', 'concluida') DEFAULT 'a_fazer'");
        } elseif ($driver === 'pgsql') {
            DB::statement('ALTER TABLE event_tasks DROP CONSTRAINT IF EXISTS event_tasks_status_check');
            DB::statement("ALTER TABLE event_tasks ADD CONSTRAINT event_tasks_status_check CHECK (status::text = ANY (ARRAY['a_fazer', 'em_andamento', 'em_revisao', 'impedimento', 'concluida']::text[]))");
        }
    }

    public function down(): void
    {
        $driver = DB::getDriverName();

        if (in_array($driver, ['mysql', 'mariadb'], true)) {
            DB::statement("ALTER TABLE event_tasks MODIFY COLUMN status ENUM('a_fazer', 'em_andamento', 'em_revisao', 'concluida') DEFAULT 'a_fazer'");
        } elseif ($driver === 'pgsql') {
            DB::statement('ALTER TABLE event_tasks DROP CONSTRAINT IF EXISTS event_tasks_status_check');
            DB::statement("ALTER TABLE event_tasks ADD CONSTRAINT event_tasks_status_check CHECK (status::text = ANY (ARRAY['a_fazer', 'em_andamento', 'em_revisao', 'concluida']::text[]))");
        }
    }
};
